"""Read-only impact/status reports and explicitly confirmed immutable rollback.

No strategy, mail, credential or ledger mutations. Optional private ledger
inputs are reduced to dates in memory and are never written into public state.
"""
from __future__ import annotations
import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
from copy import deepcopy
from zoneinfo import ZoneInfo
from calendar_runtime import canonical, validate, day_rule, require, install

ROOT = Path(__file__).resolve().parents[1]
FIELDS = ('kind', 'timezone', 'openMinute', 'closeMinute', 'postCloseMinute', 'halfDay')
HEX = re.compile(r'[0-9a-f]{64}')


def today():
    return datetime.now(ZoneInfo('Asia/Shanghai')).date()


def snapshot(root, revision=None, candidate=False):
    index = json.loads((root/'calendars/current.json').read_bytes()) if revision is None else None
    revision = index.get('sha256', '') if index is not None else revision
    require(isinstance(revision, str) and HEX.fullmatch(revision), 'ops_revision_invalid')
    path = 'calendars/releases/'+revision+'.json'
    require(index is None or index.get('schemaVersion') == 1 and index.get('path') == path, 'ops_index_invalid')
    target = root/path
    if candidate and not target.exists():target = root/'calendars/candidates'/ (revision+'.json')
    raw = target.read_bytes()
    result = validate(raw)
    require(result['revision'] == revision, 'ops_snapshot_digest_mismatch')
    return raw, result


def semantics(value):
    return {key:value[key] for key in FIELDS if key in value}


def impact(before, after, cutoff=None, ledger_dates=None):
    cutoff = cutoff or today()
    changes = []; counts = {}; historical = 0; matched = set()
    calendars = before['data']['calendars'].keys() | after['data']['calendars'].keys()
    for key in sorted(calendars):
        old = before['data']['calendars'].get(key, {}); new = after['data']['calendars'].get(key, {})
        years = set(old.get('years', {})) | set(new.get('years', {}))
        for year in sorted(years):
            cursor = date(int(year), 1, 1)
            while cursor.year == int(year):
                a = semantics(day_rule(before, key, cursor)); b = semantics(day_rule(after, key, cursor))
                if key=='CME_FUTURES':
                    for calendar,day in ((old,a),(new,b)):
                        windows=calendar.get('years',{}).get(year,{}).get('specialSessions',{}).get(cursor.isoformat())
                        if windows:day['specialSessions']=windows
                if a != b:
                    entry = {'calendarId':key, 'date':cursor.isoformat(), 'before':a, 'after':b,
                             'historical':cursor <= cutoff}
                    changes.append(entry); counts[key] = counts.get(key, 0)+1
                    historical += int(cursor <= cutoff)
                    if ledger_dates is not None and cursor.isoformat() in ledger_dates and cursor <= cutoff:
                        matched.add((key, cursor.isoformat()))
                cursor += timedelta(days=1)
    return {'schemaVersion':1, 'fromRevision':before['revision'], 'toRevision':after['revision'],
            'asOf':cutoff.isoformat(), 'changedDays':len(changes), 'historicalChangedDays':historical,
            'byCalendar':counts, 'affectedLedgerCalendarDates':len(matched) if ledger_dates is not None else None,
            'ledgerExamined':ledger_dates is not None, 'ledgerWrites':0, 'changes':changes}


def ledger_dates(folder):
    """Explicit private local input only; never expose records, symbols or values."""
    root = Path(folder); require(root.is_dir() and not root.is_symlink(), 'ops_ledger_directory_invalid')
    files = sorted(p for p in root.rglob('*.json') if not p.is_symlink())
    require(len(files) <= 2000, 'ops_ledger_file_count_exceeded')
    result = set()
    def collect(value, depth=0):
        require(depth <= 50, 'ops_ledger_depth_exceeded')
        if isinstance(value, dict):
            for key, item in value.items():
                if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', key):result.add(date.fromisoformat(key).isoformat())
                collect(item, depth+1)
        elif isinstance(value, list):
            for item in value:collect(item, depth+1)
        elif isinstance(value, str) and re.fullmatch(r'20\d{2}-\d{2}-\d{2}(?:T.*)?', value):
            result.add(date.fromisoformat(value[:10]).isoformat())
    for path in files:
        require(path.resolve().is_relative_to(root.resolve()) and path.stat().st_size <= 10_000_000, 'ops_ledger_file_invalid')
        collect(json.loads(path.read_bytes()))
    return result


def rollback_plan(root, target, expected, reason, cutoff=None):
    require(isinstance(reason, str) and 8 <= len(reason.strip()) <= 300, 'ops_rollback_reason_required')
    _, active = snapshot(root)
    require(active['revision'] == expected, 'ops_rollback_current_revision_changed')
    require(target != expected, 'ops_rollback_same_revision')
    _, previous = snapshot(root, target)
    assessment = impact(active, previous, cutoff)
    plan = {'schemaVersion':1, 'operation':'rollback', 'fromRevision':expected, 'toRevision':target,
            'reason':reason.strip(), 'reviewDate':assessment['asOf'],
            'impactSha256':hashlib.sha256(canonical(assessment)).hexdigest(),
            'changedDays':assessment['changedDays'], 'historicalChangedDays':assessment['historicalChangedDays'],
            'ledgerWrites':0}
    return {**plan, 'confirmationSha256':hashlib.sha256(canonical(plan)).hexdigest()}


def reviewed_plan(root, candidate, expected, calendar_id, year, reason, cutoff=None):
    """Review one parsed annual candidate; historical corrections stay separate."""
    cutoff=cutoff or today();year=str(year)
    require(isinstance(reason,str) and 8<=len(reason.strip())<=300,'ops_review_reason_required')
    require(isinstance(calendar_id,str) and re.fullmatch('[A-Z][A-Z0-9_]{1,40}',calendar_id)
            and re.fullmatch('20[0-9]{2}',year),'ops_review_scope_invalid')
    _,active=snapshot(root)
    require(active['revision']==expected,'ops_review_current_revision_changed')
    require(isinstance(candidate,str) and HEX.fullmatch(candidate),'ops_revision_invalid')
    raw=(root/'calendars/candidates'/(candidate+'.json')).read_bytes();proposed=validate(raw)
    require(proposed['revision']==candidate,'ops_snapshot_digest_mismatch')
    health=json.loads((root/'calendars/health.json').read_bytes())
    require(health.get('activeRevision')==expected,'ops_health_revision_mismatch')
    state=health.get('calendars',{}).get(calendar_id,{})
    spec=json.loads((root/'calendars/sources.json').read_bytes())['calendars'].get(calendar_id,{})
    require(spec.get('publishEnabled',True) and spec.get('capability') not in ('blocked','awaiting_live_validation','awaiting_source_consensus'),
            'ops_review_unvalidated_product_or_source')
    require(state.get('candidateRevisions',{}).get(year)==candidate,'ops_review_latest_candidate_required')
    record=proposed['data']['calendars'][calendar_id]['years'][year]
    proof=[p for p in state.get('sourceResults',[]) if p.get('url') in record['sources']]
    require(proof and all(p.get('status')=='ok' and HEX.fullmatch(p.get('sha256','')) for p in proof)
            and set(record['sources'])=={p.get('url') for p in proof},'ops_review_source_proof_missing')
    # Merge only the explicitly reviewed calendar/year into the latest active
    # bundle. An older candidate cannot revert unrelated markets or metadata.
    data=deepcopy(active['data'])
    data['calendars'][calendar_id]['years'][year]=deepcopy(record)
    merged_raw=canonical(data);merged=validate(merged_raw)
    report=impact(active,merged,cutoff)
    require(report['changedDays']>0,'ops_review_no_semantic_change')
    require(report['historicalChangedDays']==0,'ops_review_historical_changes_require_separate_procedure')
    plan={'schemaVersion':1,'operation':'publish-reviewed','candidateRevision':candidate,'fromRevision':expected,
          'toRevision':merged['revision'],'calendarId':calendar_id,'year':year,'reason':reason.strip(),
          'reviewDate':cutoff.isoformat(),'sourceProofSha256':hashlib.sha256(canonical(proof)).hexdigest(),
          'sourceCheckedAt':state.get('lastAttemptAt'),
          'sources':[{'url':p['url'],'sha256':p['sha256']} for p in proof],
          'impactSha256':hashlib.sha256(canonical(report)).hexdigest(),'changedDays':report['changedDays'],
          'historicalChangedDays':0,'ledgerWrites':0}
    return {**plan,'confirmationSha256':hashlib.sha256(canonical(plan)).hexdigest()},merged_raw


def publish_reviewed(root,candidate,expected,calendar_id,year,reason,confirmation,cutoff=None):
    plan,raw=reviewed_plan(root,candidate,expected,calendar_id,year,reason,cutoff)
    require(confirmation==plan['confirmationSha256'],'ops_review_confirmation_mismatch')
    revision=plan['toRevision'];path=root/'calendars/releases'/(revision+'.json')
    if path.exists():require(path.read_bytes()==raw,'immutable_calendar_conflict')
    health=json.loads((root/'calendars/health.json').read_bytes())
    require(health.get('activeRevision')==expected and snapshot(root)[1]['revision']==expected,'ops_review_current_revision_changed')
    # Validate all mutable metadata before installing the release/pointer.
    history_path=root/'calendars/operations/history.json'
    if history_path.exists():
        history=json.loads(history_path.read_bytes())
        require(history.get('schemaVersion')==1 and isinstance(history.get('events'),list),'ops_history_invalid')
    if not path.exists():path.parent.mkdir(parents=True,exist_ok=True);install(raw,path)
    health['activeRevision']=revision
    health['coverageWarnings']=coverage(validate(raw),cutoff or today())
    state=health['calendars'][calendar_id]
    state.setdefault('heldYears',{}).pop(str(year),None)
    state['status']='reviewed_published_with_held_years' if state['heldYears'] else 'reviewed_published'
    state['lastReviewedPublication']=plan
    state['reason']='; '.join(y+':'+r for y,r in state['heldYears'].items()) or None
    install_json({'schemaVersion':1,'sha256':revision,'path':'calendars/releases/'+revision+'.json'},root/'calendars/current.json')
    install_json(health,root/'calendars/health.json')
    install_json(plan,root/'calendars/operations/reviews'/(plan['confirmationSha256']+'.json'))
    record(root,'reviewed-publication',revision,{'fromRevision':expected,'confirmationSha256':confirmation})
    status(root)
    return plan


def record(root, kind, revision, details=None, now=None, run_id=None):
    now = now or datetime.now(ZoneInfo('Asia/Shanghai'))
    require(now.tzinfo is not None, 'ops_observation_time_ambiguous')
    path = root/'calendars/operations/history.json'
    history = json.loads(path.read_bytes()) if path.exists() else {'schemaVersion':1, 'events':[]}
    require(history.get('schemaVersion') == 1 and isinstance(history.get('events'), list), 'ops_history_invalid')
    run_id = run_id or os.environ.get('GITHUB_RUN_ID', '')
    if run_id:
        require(str(run_id).isdigit(), 'ops_observation_run_invalid')
        event = {'at':now.isoformat(timespec='seconds'), 'kind':kind, 'revision':revision, 'runId':str(run_id),
                 **(details or {})}
        if not any(e.get('runId') == event['runId'] and e.get('kind') == kind for e in history['events']):
            history['events'].append(event)
        history['events'] = history['events'][-730:]
        install_json(history, path)
    return history


def install_json(value, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name+'.tmp');temp.write_bytes(canonical(value));temp.replace(path)


def coverage(snapshot, cutoff):
    result=[]
    for key,cal in sorted(snapshot['data']['calendars'].items()):
        reference=[r['reference']['end'] for r in cal['years'].values()
                   if r.get('reference',{}).get('evidenceLevel')=='third_party_reference']
        if reference:
            days=(date.fromisoformat(max(reference))-cutoff).days
            result.append({'calendarId':key,'level':'critical' if days<=7 else 'warning',
                           'reason':'rolling_reference_window_ending','daysRemaining':days,
                           'thresholdDays':7 if days<=7 else 30 if days<=30 else 90})
            continue
        end=cutoff.year
        if str(end) not in cal['years']:
            result.append({'calendarId':key,'level':'critical','reason':'current_year_not_covered'});continue
        while str(end+1) in cal['years']:end+=1
        days=(date(end,12,31)-cutoff).days
        if days <= 90:result.append({'calendarId':key,'level':'critical' if days<=7 else 'warning',
                                   'reason':'next_year_not_covered','daysRemaining':days,
                                   'thresholdDays':7 if days<=7 else 30 if days<=30 else 90})
    return result


def rollback(root, target, expected, reason, confirmation, cutoff=None):
    plan = rollback_plan(root, target, expected, reason, cutoff)
    require(confirmation == plan['confirmationSha256'], 'ops_rollback_confirmation_mismatch')
    # No release bytes are changed; an explicit operation record accompanies the pointer.
    _, active = snapshot(root)
    require(active['revision'] == expected, 'ops_rollback_current_revision_changed')
    health_path = root/'calendars/health.json'
    health = json.loads(health_path.read_bytes())
    require(health.get('schemaVersion') == 1 and health.get('activeRevision') == expected, 'ops_health_revision_mismatch')
    require(isinstance(json.loads((root/'calendars/sources.json').read_bytes()).get('calendars'),dict), 'ops_sources_invalid')
    history_path=root/'calendars/operations/history.json'
    if history_path.exists():
        history=json.loads(history_path.read_bytes())
        require(history.get('schemaVersion')==1 and isinstance(history.get('events'),list),'ops_history_invalid')
    _, previous = snapshot(root,target)
    index = {'schemaVersion':1, 'sha256':target, 'path':'calendars/releases/'+target+'.json'}
    health['activeRevision'] = target; health['lastRollback'] = plan
    health['coverageWarnings']=coverage(previous,cutoff or today())
    install_json(index, root/'calendars/current.json')
    install_json(health, health_path)
    # Keep a durable audit even when this CLI is invoked outside GitHub Actions.
    event_path = root/'calendars/operations/rollbacks'/ (plan['confirmationSha256']+'.json')
    install_json(plan, event_path)
    record(root, 'rollback', target, {'fromRevision':expected, 'confirmationSha256':confirmation})
    status(root)
    return plan


def status(root=ROOT, now=None, observe=False):
    now = now or datetime.now(ZoneInfo('Asia/Shanghai'))
    require(now.tzinfo is not None, 'ops_observation_time_ambiguous')
    _, active = snapshot(root)
    health = json.loads((root/'calendars/health.json').read_bytes())
    require(health.get('activeRevision') == active['revision'], 'ops_health_revision_mismatch')
    sources = json.loads((root/'calendars/sources.json').read_bytes())['calendars']
    from calendar_watchdog import forward_gaps
    rows = []
    for key, cal in sorted(active['data']['calendars'].items()):
        item = health.get('calendars', {}).get(key, {}); spec = sources.get(key, {})
        rows.append({'calendarId':key, 'adapter':spec.get('adapter'),
                     'capability':spec.get('capability', 'annual' if spec.get('adapter') != 'source-monitor' else 'monitor'),
                     'years':sorted(cal['years']), 'sourceStatus':item.get('status', 'not_checked'),
                     'parsedYears':item.get('parsedYears',[]),'sourceMode':item.get('sourceMode'),
                     'reviewedFallbackVenues':item.get('reviewedFallbackVenues',[]),
                     'cachedVenues':item.get('cachedVenues',[]),'automaticFutureOnly':spec.get('automaticFutureOnly',False),
                     'historyPreservedThrough':item.get('historyPreservedThrough'),
                     'evidenceLevel':item.get('evidenceLevel') or spec.get('evidenceLevel','verified_source'),
                     'referenceProvider':item.get('referenceProvider') or spec.get('referenceProvider'),
                     'referenceValidFrom':item.get('referenceValidFrom'),'referenceValidThrough':item.get('referenceValidThrough'),
                     'lastAttemptAt':item.get('lastAttemptAt'), 'lastVerifiedAt':item.get('lastVerifiedAt'),
                     'reason':item.get('reason') or spec.get('blockReason'),
                     'next30Days':forward_gaps(cal,now.date()),
                     'unknownSessions':sum(len(set(r['unknownDates'])-set(r.get('specialSessions',{}))) for r in cal['years'].values())})
        if key=='CN_FUTURES':
            venues=item.get('venueValidation',{})
            rows[-1]['venueYears']={v:{k:proof.get(k,[]) for k in ('liveYears','cachedYears','reviewedYears')}
                                    for v,proof in venues.items()}
            rows[-1]['missingVenuesByYear']=item.get('missingVenuesByYear',{})
            rows[-1]['sourceModesByYear']=item.get('sourceModesByYear',{})
        if key=='A50_CFD':
            reasons={}
            for day in rows[-1]['next30Days']['unresolvedDates']:
                ref=cal['years'][day[:4]].get('reference',{})
                if day in ref.get('closedWeekdays',[]):reason='reference_closed_sina_unconfirmed'
                elif not ref.get('start','')<=day<=ref.get('end',''):reason='outside_reference'
                else:reason='special_hours_unconfirmed'
                reasons.setdefault(reason,[]).append(day)
            rows[-1]['unresolvedByReason']=reasons
        if key=='CME_FUTURES':
            rows[-1]['productWindowDiagnostics']=item.get('productWindowDiagnostics',{})
            rows[-1]['verifiedGroups']=['EQUITY_INDEX','METALS_ENERGY'] if rows[-1]['next30Days']['verifiedCmeGroupDates'] else []
            rows[-1]['grainOilseedUnverifiedDates']=sorted(rows[-1]['next30Days']['verifiedCmeGroupDates']+
                                                         rows[-1]['next30Days']['unresolvedDates'])
    history = record(root, 'status', active['revision'], now=now) if observe else (
        json.loads((root/'calendars/operations/history.json').read_bytes())
        if (root/'calendars/operations/history.json').exists() else {'events':[]})
    dates = set()
    for event in history['events']:
        if event.get('kind') not in ('status', 'check'):continue
        observed = datetime.fromisoformat(event['at'])
        if observed.tzinfo is not None and observed <= now:
            dates.add(observed.astimezone(now.tzinfo).date())
    cursor = now.date(); consecutive = 0
    while cursor in dates:consecutive += 1; cursor -= timedelta(days=1)
    blocked=[row['calendarId'] for row in rows if row['capability']=='blocked']
    reference=[row['calendarId'] for row in rows if row['evidenceLevel']=='third_party_reference']
    attention=[row['calendarId'] for row in rows if row['sourceStatus'].startswith('held_')]
    result = {'schemaVersion':1, 'activeRevision':active['revision'], 'observedAt':now.isoformat(timespec='seconds'),
              'calendars':rows, 'coverageWarnings':coverage(active,now.date()),
              'automation':{'unattendedMaintenance':True,'automaticCalendars':[r['calendarId'] for r in rows if r['automaticFutureOnly']],
                            'providerBlockedCalendars':blocked,'latestHeldCalendars':attention,
                            'thirdPartyReferenceCalendars':reference,
                            'allProviderSchedulesVerified':not blocked and not reference and all(r['lastVerifiedAt'] for r in rows)},
              'observation':{'distinctDays':len(dates), 'consecutiveDays':consecutive,
                             'thirtyDayObservationComplete':consecutive >= 30}, 'ledgerWrites':0}
    install_json(result, root/'calendars/status.json')
    lines = ['# 交易日历运行状态', '', '检查时间：'+result['observedAt'], '',
             '当前版本：`'+active['revision']+'`', '',
             '| 市场/产品 | 适配能力 | 现有覆盖年份 | 本次解析年份 | 最近来源状态 | 待处理原因 |', '|---|---|---|---|---|---|']
    for row in rows:
        cells = [row['calendarId'], row['capability'], ', '.join(row['years']), ', '.join(row['parsedYears']) or '—', row['sourceStatus'], row.get('reason') or '—']
        lines.append('| '+' | '.join(str(c).replace('|', '\\|').replace('\n', ' ') for c in cells)+' |')
    lines+=['','## 未来 30 天逐日检查','','| 市场 | 首个缺年度日期 | 已有年度内仍待核验的日期 |','|---|---|---|']
    for row in rows:
        scan=row['next30Days']
        if scan['missingAnnualDates'] or scan['unresolvedDates']:
            lines.append('| '+row['calendarId']+' | '+next(iter(scan['missingAnnualDates']),'—')+' | '+(', '.join(scan['unresolvedDates']) or '—')+' |')
        if scan['verifiedCmeGroupDates']:
            lines.append('| CME 股指、金属及能源已核验，谷物油籽待核验 | — | '+', '.join(scan['verifiedCmeGroupDates'])+' |')
    for row in rows:
        if row['evidenceLevel']=='third_party_reference':
            lines+=['',row['calendarId']+'：第三方参考日历（'+str(row['referenceProvider'])+'），有效区间 '
                    +str(row['referenceValidFrom'])+' 至 '+str(row['referenceValidThrough'])
                    +'；不是新浪提供方时段保证。区间外继续UNKNOWN，行情源仍为新浪CHA50CFD。']
    for row in rows:
        if row['calendarId']=='CN_FUTURES':
            for year,missing in row['missingVenuesByYear'].items():
                if missing and (year in {d[:4] for d in row['next30Days']['missingAnnualDates']}
                                or now.month>=10 and year==str(now.year+1)):
                    lines+=['',f"国内期货 {year} 年缺少有效来源的场所为 "+'、'.join(missing)+'。']
        elif row['calendarId']=='A50_CFD':
            for reason,days in row['unresolvedByReason'].items():
                label={'outside_reference':'超出参考区间','reference_closed_sina_unconfirmed':'嘉盛休市，新浪时段未确认',
                       'special_hours_unconfirmed':'特殊时段未确认'}[reason]
                lines+=['','A50 CFD '+label+'　'+'、'.join(days)]
        elif row['calendarId']=='CME_FUTURES':
            for day,detail in row['productWindowDiagnostics'].items():
                if detail.get('symbol'):
                    lines+=['',f"CME {day} 窗口首个冲突为 {detail['symbol']} 在 {detail['eventAtCT']} "
                             '由交易中直接进入预开盘。该窗口保留原有核验结果。']
    lines += ['', '自动维护：发现、校验、未来发布、失败恢复均无需手动派发；今天及历史日期保持不变。',
              '提供方日历未核准：'+(', '.join(blocked) or '无')+'。缺失或冲突资料不会被当作已确认时段。',
              '', '连续观察：'+str(consecutive)+'天；达到30天：'+('是' if consecutive >= 30 else '否')+'。',
              '', '来源异常时继续使用覆盖目标日期的已核验日历。未知时段不推算。回滚及历史影响分析不自动改写账本。', '']
    (root/'calendars/status.md').write_text('\n'.join(lines), encoding='utf-8')
    return result


def request_operation(value, root=ROOT):
    require(isinstance(value, dict) and set(value) <= {'operation','target','expectedCurrent','reason','confirmation','calendarId','year'},
            'ops_request_fields_invalid')
    require(all(isinstance(v,str) for v in value.values()), 'ops_request_value_invalid')
    operation = value.get('operation')
    require(operation in ('status','impact','rollback-plan','rollback','review-plan','publish-reviewed'), 'ops_request_operation_invalid')
    if operation == 'status':return status(root)
    if operation == 'impact':
        _, before = snapshot(root);_, after = snapshot(root,value.get('target',''),candidate=True)
        return impact(before,after)
    target=value.get('target','');expected=value.get('expectedCurrent','');reason=value.get('reason','')
    if operation=='review-plan':return reviewed_plan(root,target,expected,value.get('calendarId',''),value.get('year',''),reason)[0]
    if operation=='publish-reviewed':return publish_reviewed(root,target,expected,value.get('calendarId',''),value.get('year',''),reason,value.get('confirmation',''))
    if operation == 'rollback-plan':return rollback_plan(root,target,expected,reason)
    return rollback(root,target,expected,reason,value.get('confirmation',''))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=('status', 'impact', 'rollback-plan', 'rollback', 'request','review-plan','publish-reviewed'))
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--target', default=''); parser.add_argument('--expected-current', default='')
    parser.add_argument('--reason', default=''); parser.add_argument('--confirmation', default='')
    parser.add_argument('--calendar-id',default='');parser.add_argument('--year',default='')
    parser.add_argument('--ledger-dir'); parser.add_argument('--observe', action='store_true')
    args = parser.parse_args()
    if args.operation == 'request':result = request_operation(json.loads(os.environ.get('CALENDAR_OPS_REQUEST','')),args.root)
    elif args.operation == 'status':result = status(args.root, observe=args.observe)
    elif args.operation == 'impact':
        _, old = snapshot(args.root); _, new = snapshot(args.root, args.target, candidate=True)
        result = impact(old, new, ledger_dates=ledger_dates(args.ledger_dir) if args.ledger_dir else None)
    elif args.operation == 'rollback-plan':
        result = rollback_plan(args.root, args.target, args.expected_current, args.reason)
    elif args.operation=='review-plan':result=reviewed_plan(args.root,args.target,args.expected_current,args.calendar_id,args.year,args.reason)[0]
    elif args.operation=='publish-reviewed':
        require(args.ledger_dir is None,'ops_review_never_accepts_ledger_mutation')
        result=publish_reviewed(args.root,args.target,args.expected_current,args.calendar_id,args.year,args.reason,args.confirmation)
    else:
        require(args.ledger_dir is None, 'ops_rollback_never_accepts_ledger_mutation')
        result = rollback(args.root, args.target, args.expected_current, args.reason, args.confirmation)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':main()
