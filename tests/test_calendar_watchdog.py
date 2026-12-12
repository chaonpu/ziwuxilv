from copy import deepcopy
from datetime import datetime, timedelta
import base64
import hashlib
import http.client
import io
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import calendar_runtime as runtime
import calendar_watchdog as watch


class RequestRetryTests(unittest.TestCase):
    path = '/repos/chaonpu/ziwuxilv/commits/main'
    dispatch = '/repos/chaonpu/ziwuxilv/actions/workflows/calendar-sync.yml/dispatches'

    def response(self, raw=b'{"sha":"verified"}'):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = raw
        return response

    def http_error(self, code):
        return HTTPError('https://api.github.com' + self.path, code, 'test', {}, io.BytesIO())

    def test_transient_get_errors_retry_then_return_fresh_response(self):
        errors = [self.http_error(code) for code in sorted(watch.TRANSIENT_HTTP)]
        errors += [URLError('temporary DNS failure'), TimeoutError(), ConnectionResetError(),
                   http.client.IncompleteRead(b'partial')]
        for error in errors:
            with self.subTest(error=type(error).__name__, code=getattr(error, 'code', None)), \
                    patch.object(watch.urllib.request, 'build_opener') as build, \
                    patch.object(watch.time, 'sleep') as sleep, patch('builtins.print'):
                build.return_value.open.side_effect = [error, self.response()]
                self.assertEqual(watch.request(self.path), {'sha': 'verified'})
                self.assertEqual(build.return_value.open.call_count, 2)
                sleep.assert_called_once_with(2)

    def test_get_retry_budget_is_bounded_and_reports_endpoint(self):
        with patch.object(watch.urllib.request, 'build_opener') as build, \
                patch.object(watch.time, 'sleep') as sleep, patch('builtins.print') as output:
            build.return_value.open.side_effect = [self.http_error(502) for _ in range(3)]
            with self.assertRaises(HTTPError):
                watch.request(self.path, token='never-log-this-token')
            self.assertEqual(build.return_value.open.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])
            events = [json.loads(call.args[0]) for call in output.call_args_list]
            self.assertEqual(events[-1]['event'], 'calendar_api_read_failed')
            self.assertEqual(events[-1]['path'], self.path)
            self.assertNotIn('never-log-this-token', str(output.call_args_list))

    def test_permanent_http_errors_are_not_retried(self):
        for code in (400, 401, 403, 404, 422):
            with self.subTest(code=code), patch.object(watch.urllib.request, 'build_opener') as build, \
                    patch.object(watch.time, 'sleep') as sleep, patch('builtins.print'):
                build.return_value.open.side_effect = self.http_error(code)
                with self.assertRaises(HTTPError):
                    watch.request(self.path)
                self.assertEqual(build.return_value.open.call_count, 1)
                sleep.assert_not_called()

    def test_post_transport_errors_never_retry_or_sleep(self):
        for error in (self.http_error(502), URLError('uncertain'), TimeoutError(),
                      http.client.IncompleteRead(b'partial')):
            with self.subTest(error=type(error).__name__), \
                    patch.object(watch.urllib.request, 'build_opener') as build, \
                    patch.object(watch.time, 'sleep') as sleep:
                build.return_value.open.side_effect = error
                with self.assertRaises(type(error)):
                    watch.request(self.dispatch, method='POST', body={'ref': 'main'}, token='test')
                self.assertEqual(build.return_value.open.call_count, 1)
                sleep.assert_not_called()

    def test_invalid_responses_and_redirects_are_not_retried(self):
        for raw in (b'bad JSON', b'x' * (watch.MAX_BYTES + 1)):
            with self.subTest(size=len(raw)), patch.object(watch.urllib.request, 'build_opener') as build, \
                    patch.object(watch.time, 'sleep') as sleep:
                build.return_value.open.return_value = self.response(raw)
                with self.assertRaises(ValueError):
                    watch.request(self.path)
                self.assertEqual(build.return_value.open.call_count, 1)
                sleep.assert_not_called()
        with patch.object(watch.urllib.request, 'build_opener') as build, \
                patch.object(watch.time, 'sleep') as sleep:
            build.return_value.open.side_effect = ValueError('calendar_watchdog_redirect_rejected')
            with self.assertRaises(ValueError):
                watch.request(self.path)
            self.assertEqual(build.return_value.open.call_count, 1)
            sleep.assert_not_called()

    def test_exhausted_read_never_reaches_recovery(self):
        with patch.object(sys, 'argv', ['calendar_watchdog.py', '--recover']), \
                patch.object(watch.urllib.request, 'build_opener') as build, \
                patch.object(watch.time, 'sleep'), patch('builtins.print'), patch.object(watch, 'recover') as recover:
            build.return_value.open.side_effect = [self.http_error(502) for _ in range(3)]
            self.assertEqual(watch.main(), 2)
            self.assertEqual(build.return_value.open.call_count, 3)
            recover.assert_not_called()

    def test_interrupted_response_body_is_reread_from_same_url(self):
        partial = self.response()
        partial.__enter__.return_value.read.side_effect = http.client.IncompleteRead(b'partial')
        with patch.object(watch.urllib.request, 'build_opener') as build, \
                patch.object(watch.time, 'sleep') as sleep, patch('builtins.print'):
            build.return_value.open.side_effect = [partial, self.response()]
            self.assertEqual(watch.request(self.path), {'sha': 'verified'})
            calls = build.return_value.open.call_args_list
            self.assertEqual([call.args[0].full_url for call in calls],
                             ['https://api.github.com' + self.path] * 2)
            sleep.assert_called_once_with(2)


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 23, 8, 47, tzinfo=ZoneInfo('Asia/Shanghai'))
        self.raw = runtime.seed_path().read_bytes()
        self.snapshot = runtime.validate(self.raw)
        self.health = {'schemaVersion': 1, 'activeRevision': self.snapshot['revision'],
                       'calendars': {k: {'lastAttemptAt': self.now.isoformat(), 'adapter': 'test',
                                        'status': 'verified_no_change'} for k in self.snapshot['data']['calendars']}}
        self.runs = [self.sample_run(1, 'completed', 'success', hours=1, event='push')]

    def sample_run(self, rid, status='completed', conclusion='success', *, hours=1, event='workflow_dispatch'):
        return {'id': rid, 'status': status, 'conclusion': conclusion, 'head_branch': 'main',
                'path': '.github/workflows/calendar-sync.yml', 'event': event,
                'created_at': (self.now - timedelta(hours=hours)).isoformat(),
                'updated_at': (self.now - timedelta(hours=hours)).isoformat()}

    def assess(self):
        return watch.assess(self.snapshot, self.health, self.runs, self.now)

    def test_calendar_rollover_separates_product_exceptions_and_absent_years(self):
        windows=[{'startMinute':0,'endMinute':1440,'tone':'CLOSED'}]
        cal={'years':{'2026':{'unknownDates':['2026-12-24','2026-12-25'],
             'specialSessions':{'2026-12-24':{'EQUITY_INDEX':windows, 'METALS_ENERGY':windows}}}}}
        scan=watch.forward_gaps(cal,self.now.replace(month=12,day=12).date())
        self.assertEqual(['2026-12-24'],scan['verifiedCmeGroupDates'])
        self.assertEqual(['2026-12-25'],scan['unresolvedDates'])
        self.assertEqual('2027-01-01',scan['missingAnnualDates'][0])
        self.assertEqual('2027-01-11',scan['missingAnnualDates'][-1])

    def test_imminent_partial_session_gets_bounded_recheck_only_if_still_unknown(self):
        today=self.now.date()
        gap=(today+timedelta(days=14)).isoformat()
        cal={'years':{'2026':{'unknownDates':[gap]}}}
        record={'adapter':'euronext-paris','lastAttemptAt':self.now.isoformat()}
        self.assertIsNone(watch.recovery_reason(cal,record,self.now+timedelta(hours=5)))
        self.assertEqual('special_session_recheck_due',watch.recovery_reason(cal,record,self.now+timedelta(hours=6)))
        cal['years']['2026']['unknownDates']=[]
        self.assertIsNone(watch.recovery_reason(cal,record,self.now+timedelta(hours=6)))

    def test_current_checks_keep_missing_year_attention_without_unnecessary_recovery(self):
        report = self.assess()
        self.assertEqual(report['recoveryDecision'], 'within_cadence')
        cn = next(x for x in report['calendars'] if x['calendarId'] == 'CN_EQ')
        self.assertEqual(cn['coverageDaysRemaining'], 69)
        self.assertEqual(cn['limitHours'], 48)
        self.assertEqual(report['status'], 'attention')

    def test_q4_missing_year_overdue_but_covered_calendar_has_eight_days(self):
        for key in ('CN_EQ', 'US_EQ'):
            self.health['calendars'][key]['lastAttemptAt'] = (self.now - timedelta(hours=49)).isoformat()
        self.assertEqual(self.assess()['overdueCalendars'], ['CN_EQ'])
        self.assertEqual(self.assess()['recoveryDecision'], 'recovery_due')
        self.health['calendars']['US_EQ']['lastAttemptAt'] = (self.now - timedelta(hours=193)).isoformat()
        self.assertIn('US_EQ', self.assess()['overdueCalendars'])

    def test_before_q4_all_calendars_use_weekly_threshold(self):
        self.now = self.now.replace(month=9)
        self.set_health_time(self.now - timedelta(days=3))
        self.runs = [self.sample_run(1, hours=72, event='schedule')]
        self.assertFalse(self.assess()['overdueCalendars'])
        self.assertEqual(self.assess()['recoveryDecision'], 'within_cadence')

    def test_unverified_next_official_year_is_daily_even_when_seed_has_coverage(self):
        self.health['calendars']['US_EQ'].update(parsedYears=['2026'],lastAttemptAt=(self.now-timedelta(hours=49)).isoformat())
        self.assertIn('US_EQ',self.assess()['overdueCalendars'])

    def test_transport_recovery_is_daily_before_q4_but_blocked_provider_stays_weekly(self):
        self.now=self.now.replace(month=7)
        self.set_health_time(self.now)
        self.health['calendars']['US_EQ'].update(recoverableSourceFailure=True,lastAttemptAt=(self.now-timedelta(hours=49)).isoformat())
        self.health['calendars']['A50_CFD'].update(adapter='blocked-a50-provider',recoverableSourceFailure=True,
            lastAttemptAt=(self.now-timedelta(hours=49)).isoformat())
        self.assertIn('US_EQ',self.assess()['overdueCalendars'])
        self.assertNotIn('A50_CFD',self.assess()['overdueCalendars'])

    def set_health_time(self, instant):
        for rec in self.health['calendars'].values():
            rec['lastAttemptAt'] = instant.isoformat()

    def test_rolling_cfd_reference_checks_daily_before_q4(self):
        self.now=self.now.replace(month=7)
        self.set_health_time(self.now)
        self.health['calendars']['A50_CFD'].update(adapter='a50-cfd-reference',
            lastAttemptAt=(self.now-timedelta(hours=49)).isoformat())
        self.assertIn('A50_CFD',self.assess()['overdueCalendars'])

    def test_rolling_reference_coverage_uses_window_instead_of_unknown_baseline_years(self):
        cal=self.snapshot['data']['calendars']['A50_CFD']
        cal['years']['2026']['reference']={'evidenceLevel':'third_party_reference','end':'2026-11-27'}
        self.health['calendars']['A50_CFD']['adapter']='a50-cfd-reference'
        item=next(r for r in self.assess()['calendars'] if r['calendarId']=='A50_CFD')
        self.assertEqual(35,item['coverageDaysRemaining']);self.assertEqual(48,item['limitHours'])

    def test_missing_malformed_future_or_naive_timestamp_is_not_fresh(self):
        for value in (None, 'bad', '2026-10-23T08:47:00', (self.now + timedelta(hours=1)).isoformat()):
            self.health['calendars']['CN_EQ']['lastAttemptAt'] = value
            self.assertIn('CN_EQ', self.assess()['overdueCalendars'])

    def test_recent_green_run_does_not_hide_critical_coverage_or_failed_source(self):
        self.now=self.now.replace(month=12,day=20,hour=20)
        self.set_health_time(self.now-timedelta(hours=8))
        self.runs=[self.sample_run(1,hours=8,event='schedule')]
        self.health['calendars']['CN_EQ'].update(adapter='china-pair',lastSourceSuccessAt=self.now.isoformat())
        self.health['calendars']['US_EQ'].update(adapter='us-pair',recoverableSourceFailure=True,
            lastSourceSuccessAt=(self.now-timedelta(days=3)).isoformat(),sourceFailureStreak=3)
        report=self.assess()
        self.assertEqual('coverage_renewal_due',report['dataRecoveryCalendars']['CN_EQ'])
        self.assertEqual('source_recovery_due',report['dataRecoveryCalendars']['US_EQ'])
        self.assertEqual('recovery_due',report['recoveryDecision'])
        self.assertFalse(report['overdueCalendars'])
        calls=[]
        env={'GITHUB_REPOSITORY':watch.REPO,'GITHUB_REF':'refs/heads/main','GH_TOKEN':'test'}
        def send(path,**kwargs):calls.append(kwargs);return {'workflow_run_id':9}
        watch.recover(report,env,send)
        self.assertEqual({'force':False,'recovery':True},calls[0]['body']['inputs'])
        self.runs.append(self.sample_run(2,hours=1))
        self.assertEqual('dispatch_cooldown',self.assess()['recoveryDecision'])

    def test_recent_attempt_and_monitor_only_calendar_do_not_trigger_extra_recovery(self):
        self.now=self.now.replace(month=12,day=28)
        self.set_health_time(self.now)
        rec=self.health['calendars']['CN_EQ']
        rec.update(adapter='china-pair',recoverableSourceFailure=True)
        self.assertNotIn('CN_EQ',self.assess()['dataRecoveryCalendars'])
        rec.update(adapter='source-monitor',lastAttemptAt=(self.now-timedelta(hours=8)).isoformat())
        self.assertNotIn('CN_EQ',self.assess()['dataRecoveryCalendars'])

    def test_active_stuck_run_is_reported_and_never_duplicated(self):
        self.set_health_time(self.now - timedelta(days=10))
        self.runs.append(self.sample_run(2, 'queued', None, hours=2))
        report = self.assess()
        self.assertEqual(report['recoveryDecision'], 'active_run_no_duplicate')
        self.assertEqual(report['stuckRunIds'], [2])

    def test_recent_failed_dispatch_blocks_retry_for_24_hours(self):
        self.set_health_time(self.now - timedelta(days=10))
        self.runs.append(self.sample_run(2, conclusion='failure', hours=23))
        self.assertEqual(self.assess()['recoveryDecision'], 'dispatch_cooldown')
        self.runs[-1] = self.sample_run(2, conclusion='failure', hours=25)
        self.assertEqual(self.assess()['recoveryDecision'], 'recovery_due')

    def test_other_branch_or_workflow_success_does_not_hide_missing_execution(self):
        self.runs[0]['head_branch'] = 'other'
        self.assertTrue(self.assess()['workflowOverdue'])
        self.runs[0]['head_branch'] = 'main'
        self.runs[0]['path'] = '.github/workflows/other.yml'
        self.assertTrue(self.assess()['workflowOverdue'])

    def test_source_failure_is_distinct_from_overdue(self):
        self.health['calendars']['US_EQ']['status'] = 'held_preserving_active_calendar'
        report = self.assess()
        self.assertEqual(report['status'], 'attention')
        self.assertEqual(report['recoveryDecision'], 'within_cadence')

    def test_monitor_only_venue_does_not_cause_daily_network_recovery(self):
        self.health['calendars']['CN_FUTURES'].update(adapter='source-monitor',lastAttemptAt=(self.now-timedelta(days=3)).isoformat())
        report=self.assess()
        self.assertNotIn('CN_FUTURES',report['overdueCalendars'])
        self.assertEqual(next(x for x in report['calendars'] if x['calendarId']=='CN_FUTURES')['limitHours'],192)

    def test_scope_blocked_or_unvalidated_adapters_use_weekly_threshold(self):
        for adapter,capability in [('blocked-a50-provider','blocked'),('bse-equities-annual','awaiting_live_validation'),
                                   ('china-futures-consensus','awaiting_source_consensus')]:
            self.health['calendars']['CN_FUTURES'].update(adapter=adapter,capability=capability,
                lastAttemptAt=(self.now-timedelta(days=3)).isoformat())
            self.assertNotIn('CN_FUTURES',self.assess()['overdueCalendars'])

    def test_recovery_has_fixed_allowlist_and_no_force_or_strategy_dispatch(self):
        report = {**self.assess(), 'recoveryDecision': 'recovery_due'}
        env = {'GITHUB_REPOSITORY': watch.REPO, 'GITHUB_REF': 'refs/heads/main', 'GH_TOKEN': 'test-only'}
        calls = []
        def send(path, **kwargs):
            calls.append((path, kwargs)); return {'workflow_run_id': 9}
        result = watch.recover(report, env, send)
        self.assertEqual(result['recoveryRunId'], 9)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], '/repos/chaonpu/ziwuxilv/actions/workflows/calendar-sync.yml/dispatches')
        self.assertEqual(calls[0][1]['body']['inputs'], {'force': False})
        for field, bad in [('GITHUB_REPOSITORY', 'chaonpu/Runner'), ('GITHUB_REF', 'refs/heads/other')]:
            with self.assertRaises(ValueError):
                watch.recover(report, {**env, field: bad}, send)
        self.assertEqual(len(calls), 1)

    def test_ambiguous_dispatch_never_retries(self):
        calls = []
        def send(*args, **kwargs):
            calls.append(1); raise OSError('ambiguous transport failure')
        result = watch.recover({**self.assess(), 'recoveryDecision': 'recovery_due'},
                               {'GITHUB_REPOSITORY': watch.REPO, 'GITHUB_REF': 'refs/heads/main', 'GH_TOKEN': 'test'}, send)
        self.assertEqual(result['recoveryDecision'], 'dispatch_response_uncertain_no_retry')
        self.assertEqual(calls, [1])

    def test_new_recovery_run_becomes_visible_after_404(self):
        path = '/repos/chaonpu/ziwuxilv/actions/runs/9'
        queued = {**self.sample_run(9, 'queued', None), 'run_attempt': 1}
        completed = {**self.sample_run(9), 'run_attempt': 1}
        read = MagicMock(side_effect=[HTTPError(path, 404, 'missing', {}, None), queued, completed])
        with patch.object(watch.time, 'sleep') as sleep:
            self.assertEqual(watch.wait_recovery(9, read), 'success')
        self.assertEqual([call.args for call in read.call_args_list], [(path,)] * 3)
        self.assertEqual(sleep.call_count, 2)

    def test_new_recovery_run_persistent_404_has_a_bounded_visibility_window(self):
        path = '/repos/chaonpu/ziwuxilv/actions/runs/9'
        read = MagicMock(side_effect=[HTTPError(path, 404, 'missing', {}, None) for _ in range(5)])
        with patch.object(watch.time, 'sleep') as sleep, self.assertRaises(HTTPError) as error:
            watch.wait_recovery(9, read)
        self.assertEqual(error.exception.code, 404)
        self.assertEqual([call.args for call in read.call_args_list], [(path,)] * 5)
        self.assertEqual([call.args for call in sleep.call_args_list], [(15,)] * 4)

    def test_recovery_does_not_retry_denied_access_or_a_disappearing_run(self):
        path = '/repos/chaonpu/ziwuxilv/actions/runs/9'
        queued = {**self.sample_run(9, 'queued', None), 'run_attempt': 1}
        for code, prior in ((401, []), (403, []), (404, [queued])):
            read = MagicMock(side_effect=[*prior, HTTPError(path, code, 'unavailable', {}, None)])
            with self.subTest(code=code), patch.object(watch.time, 'sleep') as sleep, \
                    self.assertRaises(HTTPError) as error:
                watch.wait_recovery(9, read)
            self.assertEqual(error.exception.code, code)
            self.assertEqual([call.args for call in read.call_args_list], [(path,)] * (len(prior) + 1))
            self.assertEqual(sleep.call_count, len(prior))

    def test_tracking_errors_preserve_the_confirmed_dispatch_in_the_final_report(self):
        report = {**self.assess(), 'recoveryDecision': 'recovery_due'}
        accepted = {**report, 'recoveryDecision': 'recovery_dispatched', 'dispatched': 1, 'recoveryRunId': 9}
        for stage in ('wait', 'recheck'):
            error = HTTPError('https://api.github.com', 403, 'unavailable', {}, None)
            with self.subTest(stage=stage), patch.object(sys, 'argv', ['watchdog', '--recover']), \
                    patch.object(watch, 'inspect_remote', side_effect=[report, error]) as inspect, \
                    patch.object(watch, 'recover', return_value=accepted.copy()) as recover, \
                    patch.object(watch, 'wait_recovery', side_effect=[error if stage == 'wait' else 'success']), \
                    patch('builtins.print') as output:
                self.assertEqual(watch.main(), 2)
                recover.assert_called_once()
                self.assertEqual(inspect.call_count, 1 if stage == 'wait' else 2)
                records = [json.loads(call.args[0]) for call in output.call_args_list
                           if call.args and str(call.args[0]).startswith('{')]
                self.assertEqual(records[-1]['status'], 'unavailable')
                self.assertEqual(records[-1]['dispatched'], 1)
                self.assertEqual(records[-1]['recoveryRunId'], 9)

    def test_snapshot_and_health_are_read_at_same_commit_and_blob_checked(self):
        commit = 'a' * 40
        revision = self.snapshot['revision']
        files = {'calendars/current.json': runtime.canonical({'schemaVersion': 1, 'sha256': revision,
                 'path': 'calendars/releases/' + revision + '.json'}),
                 'calendars/releases/' + revision + '.json': self.raw,
                 'calendars/health.json': runtime.canonical(self.health)}
        refs = []
        def read(path):
            if path.endswith('/commits/main'):return {'sha': commit}
            if '/contents/' in path:
                file, ref = path.split('/contents/')[1].split('?ref=')
                refs.append(ref); raw = files[file]
                return {'type': 'file', 'path': file, 'encoding': 'base64',
                        'content': base64.b64encode(raw).decode(),
                        'sha': hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()}
            return {'workflow_runs': self.runs}
        self.assertEqual(watch.inspect_remote(read, self.now)['calendarCommit'], commit)
        self.assertEqual(refs, [commit] * 3)
        self.health['activeRevision'] = '0' * 64
        files['calendars/health.json'] = runtime.canonical(self.health)
        with self.assertRaises(ValueError):watch.inspect_remote(read, self.now)

    def test_drill_does_not_override_active_run_or_cooldown(self):
        env = {'GITHUB_REPOSITORY': watch.REPO, 'GITHUB_REF': 'refs/heads/main', 'GH_TOKEN': 'test'}
        for decision in ('active_run_no_duplicate', 'dispatch_cooldown'):
            report = {**self.assess(), 'recoveryDecision': decision}
            self.assertEqual(watch.recover(report, env, lambda *a, **k: self.fail('unwanted dispatch'), drill=True), report)


if __name__ == '__main__':unittest.main()

