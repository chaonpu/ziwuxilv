"""Strict official A-share discovery and unchanged two-venue publication gate."""
from copy import deepcopy
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
import calendar_discovery as d
import calendar_sync as s
import calendar_runtime as runtime
from test_calendar_automation import root_snapshot

TODAY=date(2026,12,24)
NOW=datetime(2026,12,24,10,tzinfo=ZoneInfo('Asia/Shanghai'))
SSE='https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml'
SZSE='https://www.szse.cn/disclosure/notice/general/t20261223_624535.html'
QUERY=d.sse_annual_query(2027,TODAY-timedelta(days=90),TODAY)


def response():
    return dict(code='0',channelCode='8319,9725',data=dict(page=0,limit=10,totalPage=1,totalSize=1,
        originKeyword='2027年部分节假日休市安排',knowledgeList=[dict(
            title='关于上海证券交易所<em>2027年</em>部分节假日休市安排的通知',
            documentId='CMS10841920_28_8319',createTime='2026-12-23 17:00:00',
            extend=[dict(name='CCHANNELCODE',value='8319'),dict(name='CURL',
                value='/disclosure/announcement//general/c/c_20261223_10841920.shtml')])]))


def wrap(obj):
    return 'cb('+json.dumps(obj,ensure_ascii=False)+')'


def script(href='./t20261223_624535.html',title='关于2027年部分节假日休市安排的通知'):
    return f"""<script>
    var curHref = '{href}';
    //var curTitle = '{title}';
    var curTitle ='{title}';
    </script>"""


# Factual date ranges, compact test text rather than a substitute official document.
NOTICE=('2027年部分节假日休市安排 元旦：1月1日到1月3日休市。春节：2月5日到2月13日休市。'
        '清明节：4月3日到4月5日休市。劳动节：5月1日到5月5日休市。端午节：6月9日休市。'
        '中秋节：9月15日休市。国庆节：10月1日到10月7日休市。')


class MainlandDiscovery(unittest.TestCase):
    def test_strict_sse_search(self):
        self.assertTrue(d.discovery_url_allowed(QUERY))
        for url in (QUERY+'&extra=1',QUERY.replace('query.sse.com.cn','example.com'),
                    QUERY.replace('limit=10','limit=100'),QUERY.replace('keyword=','other=')):
            self.assertFalse(d.discovery_url_allowed(url))
        self.assertEqual([SSE],d.sse_annual_notices(wrap(response()),QUERY))
        for field,value in [('title','关于2027年沪港通下的港股通休市安排的通知'),
                            ('title','关于2028年部分节假日休市安排的通知')]:
            obj=response();obj['data']['knowledgeList'][0][field]=value
            self.assertEqual([],d.sse_annual_notices(wrap(obj),QUERY))
        for field,value in [('documentId','CMS000_28_8319'),('createTime','2026-12-22 17:00:00')]:
            obj=response();obj['data']['knowledgeList'][0][field]=value
            with self.assertRaises(ValueError):d.sse_annual_notices(wrap(obj),QUERY)
        for path in ('//evil.example/foo','/disclosure/announcement/general/c/c_20261223_10841920.shtml?x=1',
                     '/disclosure/announcement/general/c/c_20271223_10841920.shtml'):
            obj=response();obj['data']['knowledgeList'][0]['extend'][1]['value']=path
            with self.assertRaises(ValueError):d.sse_annual_notices(wrap(obj),QUERY)
        obj=response();obj['data']['totalSize']=11
        with self.assertRaises(ValueError):d.sse_annual_notices(wrap(obj),QUERY)
        with self.assertRaises(ValueError):d.sse_annual_notices('other('+json.dumps(response())+')',QUERY)
        # A later rollover uses year/dates rather than a pinned 2027 identifier.
        future=d.sse_annual_query(2028,date(2027,10,1),date(2027,12,24))
        self.assertTrue(d.discovery_url_allowed(future))

    def test_szse_literal_only(self):
        self.assertEqual([SZSE],d.szse_script_notices(script(),d.SZSE_GENERAL,TODAY))
        for page in (script('https://evil.example/t20261223_624535.html'),
                     script(title='关于2027年深港通下的港股通交易日有关安排的通知'),
                     script('./t20271223_624535.html'),script(title='2028年休市安排'),
                     "<script>var curHref = './t20261223_624535.html';</script>"
                     "<script>var curTitle = '关于2027年部分节假日休市安排的通知';</script>",
                     script().replace("var curHref =","//var curHref =")):
            self.assertEqual([],d.szse_script_notices(page,d.SZSE_GENERAL,TODAY))
        self.assertEqual(['https://www.szse.cn/disclosure/notice/general/t20271223_624535.html'],
            d.szse_script_notices(script('./t20271223_624535.html','关于2028年部分节假日休市安排的通知'),
                                  d.SZSE_GENERAL,date(2027,12,24)))

    def test_discovery_without_pinned_urls_and_no_single_venue_publication(self):
        spec=deepcopy(s.SOURCES['CN_EQ'])
        spec['urls']=spec['urls'][:2] # prove automatic discovery, independent of fallback
        for second in (NOTICE,None,NOTICE.replace('2月5日','2月4日')):
            with tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);before=root_snapshot(root)
                # The two annual index routes are intentionally unavailable/old.
                replies={QUERY:wrap(response()),d.SZSE_GENERAL:script(),SSE:NOTICE}
                if second is not None:replies[SZSE]=second
                def fetch(url):
                    if url not in replies:raise OSError('unavailable')
                    return replies[url].encode()
                with patch.dict(s.SOURCES,{'CN_EQ':spec}),patch.object(s,'should_check',
                        side_effect=lambda cal,*a,**k:(cal==before['data']['calendars']['CN_EQ'],'test')):
                    out=s.sync(root,now=NOW,force=True,fetch=fetch)
                current=json.loads((root/'calendars/current.json').read_text())
                after=runtime.validate((root/current['path']).read_bytes())
                if second==NOTICE:
                    self.assertEqual(['CN_EQ:2027'],out['changedCalendars'])
                    year=after['data']['calendars']['CN_EQ']['years']['2027']
                    self.assertEqual({SSE,SZSE},set(year['sources']))
                    self.assertEqual(18,sum(date.fromisoformat(x).weekday()<5 for x in year['holidays']))
                    self.assertEqual([],year['unknownDates'])
                    for day,kind in [('2027-01-01','CLOSED'),('2027-01-04','NORMAL'),
                                     ('2027-02-04','NORMAL'),('2027-02-05','CLOSED'),('2027-02-15','NORMAL')]:
                        self.assertEqual(kind,runtime.day_rule(after,'CN_EQ',day)['kind'])
                    after['data']['calendars']['CN_EQ']['years'].pop('2027')
                    self.assertEqual(before['data']['calendars'],after['data']['calendars'])
                else:
                    self.assertEqual(before['revision'],after['revision'])
