"""Contract regressions for cloud-delivered CME product-group holiday windows."""
import copy
from datetime import date
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from calendar_runtime import CalendarUnavailable, canonical, validate
from calendar_automation import future_record


class CmeSpecialWindowsTest(unittest.TestCase):
    def test_reviewed_christmas_groups_resolve_only_the_six_futures(self):
        from calendar_ops import snapshot
        from calendar_runtime import day_rule
        from calendar_watchdog import forward_gaps
        _,release=snapshot(ROOT,'f4908862d571bf4bcf9ceffe05670faf751d0160f4481c235eb56a9a58f96634')
        cal=release['data']['calendars']['CME_FUTURES']
        sessions=cal['years']['2026']['specialSessions']
        dates=['2026-12-24','2026-12-25','2026-12-26']
        self.assertEqual(dates,forward_gaps(cal,date(2026,12,23),3)['verifiedCmeGroupDates'])
        for d in dates:
            self.assertEqual('UNKNOWN',day_rule(release,'CME_FUTURES',d)['kind'])
            for group,close in [('EQUITY_INDEX',795),('METALS_ENERGY',825)]:
                expected=([('OPEN',0,close),('CLOSED',close,1440)] if d==dates[0]
                          else [('CLOSED',0,1440)])
                self.assertEqual(expected,[(r['tone'],r['startMinute'],r['endMinute'])
                                           for r in sessions[d][group]])

    def setUp(self):
        self.bundle = json.loads((ROOT / "tools/calendar-seed.json").read_bytes())
        record = self.bundle["calendars"]["CME_FUTURES"]["years"]["2026"]
        self.record = record
        record["specialSessions"] = {
            "2026-11-26": {
                "EQUITY_INDEX": [
                    {"startMinute": 0, "endMinute": 780, "tone": "OPEN"},
                    {"startMinute": 780, "endMinute": 1080, "tone": "WAITING"},
                    {"startMinute": 1080, "endMinute": 1440, "tone": "OPEN"},
                ],
                "METALS_ENERGY": [
                    {"startMinute": 0, "endMinute": 870, "tone": "OPEN"},
                    {"startMinute": 870, "endMinute": 1080, "tone": "WAITING"},
                    {"startMinute": 1080, "endMinute": 1440, "tone": "OPEN"},
                ],
            },
        }

    def test_group_specific_windows_validate_even_if_calendar_date_unknown(self):
        self.assertTrue(validate(canonical(self.bundle))["revision"])

    def test_incomplete_windows_and_wrong_product_group_rejected(self):
        first = self.record["specialSessions"]["2026-11-26"]
        first["METALS_ENERGY"][0]["endMinute"] = 855
        with self.assertRaises(CalendarUnavailable):
            validate(canonical(self.bundle))
        first["METALS_ENERGY"][0]["endMinute"] = 870
        first["ICE_BRENT"] = first.pop("METALS_ENERGY")
        with self.assertRaises(CalendarUnavailable):
            validate(canonical(self.bundle))

    def test_december_globex_groups_require_all_six_futures_and_agree(self):
        from calendar_discovery import cme_product_windows,cme_query
        from calendar_ops import impact
        groups={'ES':133,'NQ':146,'YM':318,'GC':437,'SI':458,'CL':425}
        products=[]
        def event(day,clock,kind):
            return {'tradingDate':'2026-12-'+day,'eventTime':clock,'marketEventType':kind}
        for symbol,product_id in groups.items():
            clock='12:15' if symbol in ('ES','NQ','YM') else '12:45'
            days={'23':[event('23','16:00','closed'),event('24','16:45','preopen'),event('24','17:00','open')],
                  '24':[event('24',clock,'closed')],'25':[],'26':[],'27':[event('28','16:45','preopen'),event('28','17:00','open')]}
            products.append({'id':product_id,'globex':symbol,'foi':'Futures','prodGroup':symbol,
                             'tradingHours':{'schedules':[{'groupCode':symbol,'eventDate':'2026-12-'+day,
                                                         'events':events} for day,events in days.items()]}})
        payload={'props':{'hasEvents':True,'total':6,'pageNumber':1,'pageTotal':1},'products':products}
        def parse(obj):
            return cme_product_windows(json.dumps(obj),[date(2026,12,n) for n in (24,25,26)],
                                       cme_query(date(2026,12,23),date(2026,12,27)))
        windows=parse(payload)
        self.assertEqual(795,windows['2026-12-24']['EQUITY_INDEX'][0]['endMinute'])
        self.assertEqual(825,windows['2026-12-24']['METALS_ENERGY'][0]['endMinute'])
        self.assertEqual([{'startMinute':0,'endMinute':1440,'tone':'CLOSED'}],windows['2026-12-25']['METALS_ENERGY'])
        before=validate(canonical(self.bundle))
        self.record['specialSessions'].update(windows)
        assessment=impact(before,validate(canonical(self.bundle)),date(2026,12,1))
        self.assertEqual({'CME_FUTURES':3},assessment['byCalendar'])
        self.assertEqual(0,assessment['historicalChangedDays'])
        changes=[('eventTime','12:14'),('marketEventType','settlement'),('tradingDate','2026-12-25')]
        for field,value in changes:
            broken=copy.deepcopy(payload)
            broken['products'][0]['tradingHours']['schedules'][1]['events'][0][field]=value
            with self.assertRaises(ValueError):parse(broken)
        products.pop()
        with self.assertRaises(ValueError):parse(payload)

    def test_automatic_affected_day_refresh_keeps_audited_hours(self):
        parsed = copy.deepcopy(self.record)
        parsed.pop("specialSessions")
        merged = future_record(self.record, parsed, date(2026, 11, 26))
        self.assertEqual(merged["specialSessions"], self.record["specialSessions"])
        self.assertTrue(validate(canonical({
            **self.bundle,
            "calendars": {**self.bundle["calendars"], "CME_FUTURES": {
                **self.bundle["calendars"]["CME_FUTURES"], "years": {
                    **self.bundle["calendars"]["CME_FUTURES"]["years"], "2026": merged
                }
            }}
        }))["revision"])


if __name__ == "__main__":
    unittest.main()
