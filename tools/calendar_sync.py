"""Official-source calendar maintenance: weekly, Q4 daily for missing years.

Only supported, complete official formats may change active calendars. Other
venues are monitored for source changes, never interpreted as empty holidays.
"""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import http.cookiejar
import urllib.request
import calendar_venue_transport as venue_transport
from urllib.parse import urlparse, urljoin, parse_qs, urlencode
from zoneinfo import ZoneInfo
from calendar_runtime import canonical, validate, require
from calendar_discovery import b3_listing, b3_notices, b3_pdf_url, cme_queries, cme_product_windows, discovery_url_allowed, sse_annual_query, sse_annual_notices, sse_annual_query_allowed, szse_script_notices, SZSE_GENERAL
from calendar_watchdog import coverage_horizon, recovery_reason, automatically_publishable, near_special
from calendar_automation import fetch_retry, discover_documents, future_record, save_venue_cache, load_venue_cache, sgx_cms_url

ROOT = Path(__file__).resolve().parents[1]
MONTHS = {name:i for i,name in enumerate(('January','February','March','April','May','June','July','August','September','October','November','December'),1)}
LABELS = ('元旦','春节','清明节','劳动节','端午节','中秋节','国庆节')


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(); self.rows=[]; self.row=None; self.cell=None; self.text=[]; self.hidden=0;self.row_text_indices=[];self.row_text_index=0
        self.feed(html)
    def handle_starttag(self, tag, attrs):
        if tag in ('script','style'):self.hidden+=1
        if tag=='tr':self.row=[];self.row_text_index=len(self.text)
        if tag in ('td','th') and self.row is not None:self.cell=[]
        if tag in ('p','br','tr','div','li','h1','h2','h3','h4'):self.text.append('\n')
    def handle_endtag(self, tag):
        if tag in ('script','style'):self.hidden=max(0,self.hidden-1)
        if tag in ('td','th') and self.cell is not None:
            self.row.append(' '.join(' '.join(self.cell).split()));self.cell=None
        if tag=='tr' and self.row is not None:
            self.rows.append(self.row);self.row_text_indices.append(self.row_text_index);self.row=None
    def handle_data(self, value):
        if not self.hidden:
            self.text.append(value)
            if self.cell is not None:self.cell.append(value)
    def plain(self):return re.sub(r'[ \t\r\f\v]+',' ',''.join(self.text))


def blank(year, sources):
    return dict(coverageStart=f'{year}-01-01',coverageEnd=f'{year}-12-31',verified=True,
                sources=sources,holidays={},unknownDates=[],overrides={})


def parse_china(html):
    text=Page(html).plain()
    text=re.sub(r'(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])','',text)
    text=re.sub(r'(?<=\d)\s+(?=\d\s*年)', '', text)
    title=re.search(r'(20\d{2})\s*年\s*(?:部分节假日|全年)?\s*休市安排',text)
    require(title is not None,'china_annual_title_missing')
    year=int(title[1]); out=blank(year,[])
    # Both exchange pages explicitly name all seven annual holiday groups.
    for label in LABELS:
        part=re.search(re.escape(label)+r'\s*[:：]?\s*(.*?)休市',text[title.end():],re.S)
        require(part is not None,'china_annual_holiday_missing:'+label)
        values=re.findall(r'(\d{1,2})月(\d{1,2})日',part[1])
        require(len(values) in (1,2),'china_holiday_range_ambiguous')
        start=date(year,*map(int,values[0]));end=date(year,*map(int,values[-1]))
        require(0<=(end-start).days<=16,'china_holiday_range_invalid')
        while start<=end:
            require(start.isoformat() not in out['holidays'],'china_holiday_overlap')
            out['holidays'][start.isoformat()]=label;start+=timedelta(days=1)
    require(15<=len(out['holidays'])<=55,'china_annual_count_invalid')
    return {str(year):out}


def parse_china_english(html):
    text=Page(html).plain()
    title=re.search(r'Stock Market Holiday Schedule\s*\(\s*(20\s*\d\s*\d)\s*\)',text)
    require(title is not None,'szse_english_annual_title_missing')
    year=int(re.sub(r'\s','',title[1]));out=blank(year,[])
    names=('New Year','Spring Festival','Qingming Festival','Labour Day','Dragon Boat Festival','Mid-Autumn Festival','National Day')
    for name,label in zip(names,LABELS):
        found=re.search(re.escape(name)+r'\s*[:：](.*?)resume trading',text[title.end():],re.S)
        require(found is not None,'szse_english_holiday_missing:'+name)
        values=re.findall(r'('+'|'.join(MONTHS)+r')\s*(\d{1,2})(?:st|nd|rd|th)?',found[1])
        require(len(values) in (1,2),'szse_english_range_ambiguous')
        start=date(year,MONTHS[values[0][0]],int(values[0][1]));end=date(year,MONTHS[values[-1][0]],int(values[-1][1]))
        require(0<=(end-start).days<=16,'szse_english_range_invalid')
        while start<=end:out['holidays'][start.isoformat()]=label;start+=timedelta(days=1)
    require(15<=len(out['holidays'])<=55,'szse_english_annual_count_invalid')
    return {str(year):out}


def parse_jpx(html):
    out={}
    short={name[:3]:number for name,number in MONTHS.items()}
    for year,block in re.findall(r'<h2\b[^>]*>\s*(?:<[^>]+>\s*)*(20\d{2})(?:\s*</[^>]+>)*\s*</h2>(.*?)(?=<h2\b|$)',html,re.S):
        record=blank(year,[])
        for row in Page(block).rows:
            if len(row)!=2:continue
            found=re.fullmatch(r'([A-Z][a-z]{2})\.?\s+(\d{1,2})\s*\([A-Za-z]+\.?\)',row[0])
            require(found is not None,'jpx_holiday_row_format_changed')
            day=date(int(year),short[found[1]],int(found[2]))
            if day.isoweekday()<=5:record['holidays'][day.isoformat()]='休市'
        require(15<=len(record['holidays'])<=25,'jpx_annual_count_invalid')
        out[year]=record
    require(bool(out),'jpx_annual_tables_missing')
    return out


def english_day(cell, year):
    found=re.search(r'('+'|'.join(MONTHS)+r')\s+(\d{1,2})\b',cell)
    if not found:
        require(bool(re.fullmatch(r'[—–\-\s*]*',cell)),'us_holiday_date_missing')
        return None
    return date(int(year),MONTHS[found[1]],int(found[2])).isoformat()


def parse_nyse(html):
    # Footnote numbers on the holiday header and on the 2028 dash aren't dates.
    def strip_reference(match):
        note=Page(match[1]).plain().strip()
        return ' ' if re.fullmatch(r'(?:\d{1,2}|\*+)?',note) else match[0]
    html=re.sub(r'<sup\b[^>]*>(.*?)</sup\s*>',strip_reference,html,flags=re.I|re.S)
    page=Page(html); rows=page.rows
    header=next((r for r in rows if r and re.fullmatch(r'holiday(?:\s*(?:\d{1,2}|\*+))?',r[0],re.I) and len(r)>=3),None)
    require(header is not None,'nyse_annual_table_missing')
    years=header[1:]
    require(all(re.fullmatch(r'20\d{2}',y) for y in years),'nyse_year_header_invalid')
    require(1<=len(years)<=5 and len(set(years))==len(years),'nyse_year_header_invalid')
    out={y:blank(y,[]) for y in years}; names=['元旦','马丁·路德·金纪念日','华盛顿诞辰日','耶稣受难日','阵亡将士纪念日','六月节','独立日','劳动节','感恩节','圣诞节']
    start=rows.index(header)+1; holiday_rows=rows[start:start+10]
    require(len(holiday_rows)==10 and all(len(r)==len(header) for r in holiday_rows),'nyse_annual_rows_incomplete')
    expected=['New Year','Martin Luther','Washington','Good Friday','Memorial','Juneteenth','Independence','Labor','Thanksgiving','Christmas']
    for row,label,name in zip(holiday_rows,expected,names):
        require(label in row[0],'nyse_holiday_order_changed')
        for year,cell in zip(years,row[1:]):
            if (label=='New Year' and date(int(year),1,1).weekday()==5
                    and re.fullmatch(r'[—–−-]\s*(?:²|\*+|2|\(2\)|\[2\])?',cell)):
                continue
            try:
                value=english_day(cell,year)
            except ValueError as exc:
                raise ValueError('nyse_date_invalid:'+year+':'+label) from exc
            require(value is not None,'nyse_date_missing:'+year+':'+label)
            out[year]['holidays'][value]=name
    text=page.plain()
    require('close early' in text and '1:00 p.m.' in text,'nyse_early_close_section_missing')
    sections=re.findall(r'will close early at 1:00 p\.m\.(.*?)(?=NYSE American|All times are Eastern Time|\n\s*\n|$)',text,re.S)
    require(bool(sections),'nyse_early_close_format_changed')
    for section in sections:
        for month,day,year in re.findall(r'('+'|'.join(MONTHS)+r')\s+(\d{1,2}),\s*(20\d{2})',section):
            if year in out:
                value=date(int(year),MONTHS[month],int(day)).isoformat()
                out[year]['overrides'][value]={'closeMinute':780,'postCloseMinute':1020}
    require(all(9<=len(r['holidays'])<=10 and 1<=len(r['overrides'])<=3 for r in out.values()),'nyse_annual_counts_invalid')
    return out


def parse_nasdaq(html):
    page=Page(html);text=page.plain()
    title=re.search(r'Holiday Schedule\s*(20\d{2})',text)
    require(title is not None,'nasdaq_annual_title_missing')
    year=title[1];out=blank(year,[])
    for row in page.rows:
        if len(row)<3:continue
        if not re.search(r'\b'+year+r'\b',row[0]):continue
        if not any(month in row[0] for month in MONTHS):continue
        value=english_day(row[0],year)
        if not value:continue
        if 'Closed' in row[2]:out['holidays'][value]='休市'
        elif '1:00' in row[2]:out['overrides'][value]={'closeMinute':780,'postCloseMinute':1020}
    require(9<=len(out['holidays'])<=10 and 1<=len(out['overrides'])<=3,'nasdaq_annual_counts_invalid')
    return {year:out}


def stable_us_dates(record):
    return set(record['holidays']),record['overrides']


def parse_nasdaq_market_activity(html):
    """Official Nasdaq market-activity HTML alternative, cash market only."""
    page=Page(html);text=page.plain()
    require('Nasdaq Trading Schedule' in text and 'U.S. Market Holidays & Trading Hours' in text,
            'nasdaq_market_activity_scope_invalid')
    # Nasdaq now publishes a separate table per year below one plural heading.
    # Bind the year to every date in its table, never to the page's first year.
    titles=set(re.findall(r'(20\d{2})\s+U\.S\. Stock Market Holiday Schedule\b',text))
    multi=bool(re.search(r'U\.S\.\s+Stock Market Holiday Schedules\b',text))
    require(multi or len(titles)==1,'nasdaq_market_activity_year_ambiguous')
    tables={}
    for table in re.findall(r'<table\b[^>]*>.*?</table>',html,re.I|re.S):
        rows=Page(table).rows
        if not rows or rows[0]!=['Holiday','Date','Market Status']:continue
        require(10<=len(rows)-1<=13,'nasdaq_market_activity_annual_rows_incomplete')
        match=re.search(r',\s*(20\d{2})$',rows[1][1]) if len(rows[1])==3 else None
        require(match and (multi or match[1] in titles),'nasdaq_market_activity_year_ambiguous')
        year=match[1]
        out=blank(year,[])
        for row in rows[1:]:
            require(len(row)==3 and re.fullmatch(r'('+'|'.join(MONTHS)+r')\s+\d{1,2},\s*'+year,row[1]),
                    'nasdaq_market_activity_date_invalid')
            day=english_day(row[1],year)
            require(day not in out['holidays'] and day not in out['overrides']
                    and date.fromisoformat(day).isoweekday()<=5,'nasdaq_market_activity_duplicate_or_weekend')
            if row[2]=='Closed' and 'early close' not in row[0].lower():out['holidays'][day]=row[0]
            elif re.fullmatch(r'1:00\s*p\.m\.(?:\s+ET)?',row[2],re.I) and 'early close' in row[0].lower():
                out['overrides'][day]={'closeMinute':780,'postCloseMinute':1020}
            else:raise ValueError('nasdaq_market_activity_unknown_session')
        require(9<=len(out['holidays'])<=10 and 1<=len(out['overrides'])<=3,'nasdaq_market_activity_annual_counts_invalid')
        require(year not in tables or stable_us_dates(tables[year])==stable_us_dates(out),
                'nasdaq_market_activity_table_missing_or_conflicting')
        tables[year]=out
    require(1<=len(tables)<=5,'nasdaq_market_activity_table_missing_or_conflicting')
    return tables


def parse_twse(payload, *, english=False):
    obj=json.loads(payload)
    if obj.get('stat')=='很抱歉，沒有符合條件的資料!':return {}
    require(obj.get('stat')=='ok' and isinstance(obj.get('data'),list),'twse_response_invalid')
    year=str(obj.get('queryYear',''))
    require(bool(re.fullmatch(r'20\d{2}',year)) and obj.get('date')==year+'0101','twse_year_invalid')
    title=obj.get('title','')
    require((title=='Holiday Schedule of '+year) if english else bool(re.fullmatch(str(int(year)-1911)+r'\s*年市場開休市日期',title)), 'twse_annual_title_invalid')
    require(obj.get('fields')==(['Date','Description'] if english else ['日期','名稱','說明']),'twse_fields_changed')
    if not obj['data'] and obj.get('total')==0:return {}
    out=blank(year,[]);seen=set()
    for row in obj['data']:
        require(isinstance(row,list) and len(row)==(2 if english else 3),'twse_row_invalid')
        day=date.fromisoformat(row[0]);name=row[1]
        require(str(day.year)==year and day.isoformat() not in seen and isinstance(name,str) and bool(name),'twse_row_date_invalid')
        seen.add(day.isoformat())
        if not english and ('開始交易日' in name or '最後交易日' in name):continue
        if not english:require('放假' in row[2] or '補假' in row[2] or '市場無交易' in name,'twse_unknown_event')
        if day.isoweekday()<=5:out['holidays'][day.isoformat()]=name
    require(12<=len(out['holidays'])<=30,'twse_annual_incomplete')
    return {year:out}


def parse_lse(html):
    out={};names={}
    for row in Page(html).rows:
        if len(row)!=4 or not re.search(r'20\d{2}',row[0]):continue
        found=re.fullmatch(r'(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (\d{1,2}) ('+'|'.join(MONTHS)+r') (20\d{2})',row[0])
        require(found is not None,'lse_date_format_changed')
        weekday,number,month,year=found.groups();day=date(int(year),MONTHS[month],int(number))
        require(day.strftime('%A')==weekday,'lse_date_weekday_mismatch')
        record=out.setdefault(year,blank(year,[]));labels=names.setdefault(year,[])
        require(day.isoformat() not in record['holidays'] and day.isoformat() not in record['overrides'],'lse_duplicate_date')
        if row[2].startswith('NON-trading day.'):
            record['holidays'][day.isoformat()]=row[1];labels.append(row[1])
        elif row[2].startswith('Markets closing process commences from 12:30 London time.'):
            require('half day' in row[1],'lse_special_session_changed')
            record['overrides'][day.isoformat()]={'closeMinute':750}
        else:raise ValueError('lse_unknown_market_status')
    expected=('New Year','Good Friday','Easter Monday','Early May','Spring Bank','Summer Bank','Christmas Day','Boxing Day')
    # The LSE table is rolling. Partial first/last years are never full coverage.
    complete={y:r for y,r in out.items() if len(r['holidays'])==8 and len(r['overrides'])==2
              and all(sum(n in label for label in names[y])==1 for n in expected)}
    require(bool(complete),'lse_complete_annual_schedule_missing')
    return complete


def parse_xetra(html):
    page=Page(html);text=page.plain()
    require('Non-trading days at Frankfurter' in text and 'No trading but settlement is open' in text,'xetra_scope_missing')
    rows=page.rows;header=next((r for r in rows if r and not r[0] and len(r)>1 and all(re.fullmatch(r'20\d{2}',c) for c in r[1:])),None)
    require(header is not None and len(set(header[1:]))==len(header)-1,'xetra_year_header_invalid')
    out={y:blank(y,[]) for y in header[1:]}
    labels=("New Year's Day",'Good Friday','Easter Monday','Labor Day','Christmas Eve**','Christmas Day','Boxing Day',"New Year's Eve**")
    selected=rows[rows.index(header)+1:rows.index(header)+9]
    require(len(selected)==8,'xetra_annual_rows_missing')
    months={name[:3]:m for name,m in MONTHS.items()}
    for row,label in zip(selected,labels):
        require(len(row)==len(header) and row[0]==label,'xetra_holiday_table_changed')
        for year,cell in zip(header[1:],row[1:]):
            found=re.fullmatch(r'(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) ([A-Z][a-z]{2}) (\d{2}), '+year,cell)
            require(found is not None,'xetra_date_format_changed')
            weekday,month,number=found.groups();day=date(int(year),months[month],int(number))
            require(day.strftime('%A')==weekday,'xetra_date_weekday_mismatch')
            out[year]['holidays'][day.isoformat()]=label
    # The annual page explicitly leaves the final session's clocks to a later
    # circular. Keep that one session UNKNOWN; never infer normal closing time.
    for year,record in out.items():
        cursor=date(int(year),12,31)
        while cursor.isoweekday()>5 or cursor.isoformat() in record['holidays']:cursor-=timedelta(days=1)
        record['unknownDates']=[cursor.isoformat()]
    return out


def parse_euronext_paris(html):
    require('Calendar of business days' in Page(html).plain(),'euronext_annual_title_missing')
    groups=[Page(table).rows for table in re.findall(r'<table\b[^>]*>.*?</table>',html,re.S)]
    groups=[g for g in groups if g and g[0] and g[0][0]=='Euronext Holidays']
    out={}
    for group in groups:
        header=group[0]
        require(header.count('Paris')==1,'euronext_paris_column_missing')
        column=header.index('Paris');years={y for r in group[1:] for y in re.findall(r'20\d{2}',r[0])}
        require(len(years)==1,'euronext_annual_year_ambiguous')
        year=years.pop();record=blank(year,[]);explicit=set();closed_labels=[]
        for row in group[1:]:
            require(len(row)==len(header),'euronext_row_shape_changed')
            status=row[column].strip('* ')
            found=re.fullmatch(r'(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday) (\d{1,2}) ('+'|'.join(MONTHS)+r')(?: '+year+r')?(?: \(.*\))?',row[0])
            if found:explicit.add(date(int(year),MONTHS[found[2]],int(found[1])).isoformat())
            if status in ('Full Trading Day','Full Day Trading'):continue
            require(status in ('Closed','Half Trading Day','Half Day Trading'),'euronext_paris_status_unknown')
            require(found is not None,'euronext_single_date_missing')
            day=date(int(year),MONTHS[found[2]],int(found[1])).isoformat()
            require(day not in record['holidays'] and day not in record['unknownDates'],'euronext_duplicate_date')
            if status=='Closed':record['holidays'][day]='休市';closed_labels.append(row[0])
            else:record['unknownDates'].append(day)
        require(2<=len(record['holidays'])<=8 and 0<=len(record['unknownDates'])<=3
                and all(any(label in row for row in closed_labels) for label in ('Good Friday','Easter Monday')),'euronext_annual_incomplete')
        # Weekends can leave Paris with only three full weekday closures (2027).
        # Verify the expected annual sections instead of imposing a five-day
        # count, and require explicit year-end rows so truncation cannot silently
        # turn an omitted half-day into a normal full trading session.
        for month,number in ((1,1),(5,1),(12,25),(12,26)):
            d=date(int(year),month,number)
            require(d.isoweekday()>5 or d.isoformat() in record['holidays'],'euronext_fixed_holiday_section_missing')
        for number in (24,31):
            d=date(int(year),12,number)
            require(d.isoweekday()>5 or d.isoformat() in explicit,'euronext_year_end_section_missing')
        out[year]=record
    require(bool(out),'euronext_annual_table_missing')
    return out


def verify_sgx_cash_monitor(records):
    """Bounded annual-date witness; monitoring does not authorize calendar changes.

    In CI the www.sgx.com securities landing page only serves a
    browser-version warning. The official SGX Rulebook and government MOM
    page are readable; independent POEMS supplies a cross-check for 2026
    half-day dates. Its calendar is never substituted for official SGX data.
    """
    require(len(records)==3 and all(record.get('status')=='ok' for record in records),
            'sgx_cash_calendar_source_unavailable')
    rulebook,mom=(' '.join(Page(record['text']).plain().split()) for record in records[:2])
    broker_document=Page(records[2]['text'])
    broker=' '.join(broker_document.plain().split())
    require('Half-Day Trading' in rulebook and 'Mid-Day Break' in rulebook
            and ('12:16' in rulebook or '12.16' in rulebook)
            and ('17:16' in rulebook or '17.16' in rulebook),
            'sgx_official_rulebook_market_hours_unverifiable')
    require('Public holidays' in mom and '1 January 2027' in mom
            and '9 August 2027' in mom and '17 February 2026' in mom,
            'mom_singapore_holiday_evidence_unverifiable')
    # POEMS has separate HTML table cells for each holiday, date and type.
    # "FebruaryMonday16 February..." in plain text has no word boundary
    # before the holiday name. Validate actual rows, not a flattened regex.
    def half_day(day,month):
        date_cell=f'{day} {month}'
        return any(date_cell in row and 'Partial' in row for row in broker_document.rows)
    require('Holiday 2026' in broker
            and all(half_day(day,month) for day,month in
                    (('16','February'),('24','December'),('31','December'))),
            'independent_2026_sgx_half_day_evidence_unverifiable')
    return True


def should_check(cal, health, now, force=False, *, adapter=None, recovery=False):
    next_year=str(now.year+1)
    missing=next_year not in cal['years'] or ('parsedYears' in health and next_year not in health['parsedYears'])
    rolling=adapter=='a50-cfd-reference'
    policy={**health,'adapter':adapter or ''}
    auto=automatically_publishable(policy)
    near_end=auto and coverage_horizon(cal,now.date(),rolling=rolling)<=30
    special=auto and near_special(cal,now.date())
    daily=special or rolling or adapter=='sgx-cash-source-monitor' or (auto and (near_end or now.month>=10 and missing))
    hours=24 if daily else 168
    reason='rolling_reference_daily' if rolling else 'q4_missing_next_year' if daily and missing and now.month>=10 else 'coverage_renewal_daily' if near_end else 'weekly'
    if special and reason=='weekly':reason='special_session_daily'
    if recovery and not force:
        extra=recovery_reason(cal,policy,now)
        if extra:return True,extra
    previous=health.get('lastAttemptAt')
    if not previous:return True,reason
    try:
        prior=datetime.fromisoformat(previous)
        require(prior.tzinfo is not None,'ambiguous_check_timestamp')
        prior=prior.astimezone(now.tzinfo)
        age=(now-prior).total_seconds()
        require(age>=-300,'future_check_timestamp')
    except (TypeError,ValueError):return True,'invalid_check_timestamp'
    if (health.get('recoverableSourceFailure') and adapter!='source-monitor'
            and not (adapter or '').startswith('blocked-') and age>=24*3600):
        return True,'automatic_source_recovery'
    # The weekly cron runs on Sunday, not the ISO Monday week boundary.
    week_start=lambda value:value.date()-timedelta(days=value.isoweekday()%7)
    period_changed=(now.date()>prior.date()) if daily else week_start(now)>week_start(prior)
    return force or period_changed or age>=hours*3600, 'manual' if force else reason


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        before, after = urlparse(req.full_url), urlparse(newurl)
        require(after.scheme == 'https' and after.hostname == before.hostname
                and after.port in (None, 443) and not after.username, 'calendar_source_redirect_domain_changed')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_krx(year):
    require(re.fullmatch(r'20\d{2}', str(year)), 'krx_query_year_invalid')
    base = 'https://global.krx.co.kr'
    path = '/contents/GLB/05/0501/0501110000/GLB0501110000.jsp'
    opener = urllib.request.build_opener(SameHostRedirect(), urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    headers = {'User-Agent':'Mozilla/5.0 ZiWuXiLv-Calendar/1.0', 'Referer':base+path,
               'X-Requested-With':'XMLHttpRequest'}
    def read(url, body=None, maximum=2_000_000):
        request = urllib.request.Request(url, headers=headers,
            data=None if body is None else urlencode(body).encode())
        with opener.open(request, timeout=15) as response:raw = response.read(maximum+1)
        require(0 < len(raw) <= maximum, 'krx_response_size_invalid')
        return raw
    page = read(base+path).decode('utf-8')
    require('Market Closing(Holiday)' in page and 'glb0501110000_01' in page, 'krx_public_form_changed')
    query = urlencode({'name':'form', 'bld':'GLB/05/0501/0501110000/glb0501110000_01'})
    code = read(base+'/contents/COM/GenerateOTP.jspx?'+query, maximum=8192).decode().strip()
    require(10 < len(code) <= 8192 and '<' not in code, 'krx_public_query_code_invalid')
    raw = read(base+'/contents/GLB/99/GLB99000001.jspx',
               {'search_bas_yy':str(year), 'gridTp':'KRX', 'code':code, 'pagePath':path})
    return canonical({'year':int(year), 'market':'KRX_CASH', 'response':json.loads(raw)})


def source_text(raw, url=None):
    from calendar_pdf import bse_notice_id, bse_equity_notice
    from calendar_rollover import PARIS_2026_XLSX, paris_reviewed_workbook
    if url == PARIS_2026_XLSX:
        return canonical(paris_reviewed_workbook(raw)).decode()
    notice=bse_notice_id(url)
    if notice:return canonical(bse_equity_notice(raw,notice[1])).decode()
    if url and 'bseindia.com' in (urlparse(url).hostname or '') and '/Equity_Master_Circular' in url:
        from calendar_pdf import bse_equity_tables
        return canonical(bse_equity_tables(raw)).decode()
    if url and urlparse(url).hostname=='api2.sgx.com' and re.search(r'/SGX%20Calendar%20(20\d{2})(?:_[0-9]+)?\.pdf$',url):
        from calendar_pdf import sgx_facts
        year=int(re.search(r'SGX%20Calendar%20(20\d{2})',url)[1])
        return canonical(sgx_facts(raw,year)).decode()
    if url and b3_pdf_url(url):require(raw.startswith(b'%PDF-'),'b3_expected_pdf_bytes')
    if raw.startswith(b'%PDF'):
        result = subprocess.run(['pdftotext','-raw','-','-'], input=raw, capture_output=True, timeout=15)
        require(result.returncode == 0 and 0 < len(result.stdout) <= 2_000_000, 'calendar_pdf_text_invalid')
        return result.stdout.decode('utf-8-sig')
    charset=re.search(br'charset\s*=\s*["\']?\s*(gb2312|gbk|gb18030)',raw[:8192],re.I)
    return raw.decode('gb18030' if charset else 'utf-8-sig')


def source_get(url, *, recovery=None):
    allowed={url for spec in SOURCES.values() for url in spec['urls']+spec.get('discoveryUrls',[])}
    allowed.update(u for spec in SOURCES.values() for values in spec.get('venueAlternatives',{}).values() for u in values)
    allowed.update(u for spec in SOURCES.values() for rule in spec.get('venueDiscovery',[]) for u in rule['urls'])
    allowed.update(spec['discoveryConfig'] for spec in SOURCES.values() if spec.get('discoveryConfig'))
    allowed.update(spec['holidayAlternativeUrl'] for spec in SOURCES.values() if spec.get('holidayAlternativeUrl'))
    allowed.update(u for spec in SOURCES.values() for u in spec.get('holidayAdditionalUrls',[]))
    allowed.update(u for spec in SOURCES.values() for urls in spec.get('closingNotices',{}).values() for u in urls)
    allowed.update(spec['nasdaqAlternativeUrl'] for spec in SOURCES.values() if spec.get('nasdaqAlternativeUrl'))
    discovered_szse=(urlparse(url).scheme=='https' and urlparse(url).hostname=='www.szse.cn'
                     and bool(re.fullmatch(r'/disclosure/notice/general/t[0-9]{8}_[0-9]+\.html',urlparse(url).path)))
    year_query=any(spec.get('yearQuery') and any(re.fullmatch(re.escape(base)+
        (r'\?search_bas_yy=20\d{2}' if spec.get('yearParameter') else r'&date=20\d{2}0101'),url) for base in spec['urls']) for spec in SOURCES.values())
    discovered_document=any(re.fullmatch(pattern,url) for spec in SOURCES.values() for pattern in spec.get('documentPatterns',[]))
    discovered_document=discovered_document or any(re.fullmatch(p,url) for spec in SOURCES.values() for r in spec.get('venueDiscovery',[]) for p in r['documentPatterns'])
    parsed=urlparse(url);query=parse_qs(parsed.query)
    sgx_cms=(parsed.scheme=='https' and parsed.netloc=='api2.sgx.com' and parsed.path=='/content-api'
             and set(query)=={'queryId','variables'} and len(query['queryId'])==len(query['variables'])==1
             and re.fullmatch('[0-9a-f]{40}:page',query['queryId'][0])
             and json.loads(query['variables'][0])=={'path':'/fx-solutions/trading','lang':'EN'})
    require(url in allowed or discovered_szse or year_query or discovered_document or sgx_cms or discovery_url_allowed(url),'unregistered_calendar_source')
    if urlparse(url).hostname == 'global.krx.co.kr' and year_query:
        return fetch_krx(parse_qs(urlparse(url).query)['search_bas_yy'][0])
    headers={'User-Agent':'Mozilla/5.0 ZiWuXiLv-Calendar/1.0','Accept':'text/html,application/pdf,application/json'}
    from calendar_pdf import bse_notice_id
    if bse_notice_id(url):headers['Referer']='https://www.bseindia.com/'
    if sse_annual_query_allowed(url):headers['Referer']='https://www.sse.com.cn/'
    if recovery is not None:
        return venue_transport.recover(url,headers,recovery)
    req=urllib.request.Request(url,headers=headers)
    with urllib.request.build_opener(SameHostRedirect()).open(req,timeout=15) as response:
        final=response.geturl()
        if discovery_url_allowed(url):require(url==final,'calendar_discovery_final_url_changed')
        require(urlparse(final).scheme=='https' and urlparse(final).hostname==urlparse(url).hostname,'calendar_source_redirect_domain_changed')
        maximum=6_000_000 if (urlparse(url).hostname=='api2.sgx.com' and '/SGX%20Calendar%20' in url) or '/Equity_Master_Circular' in url else 2_000_000
        raw=response.read(maximum+1)
    require(0<len(raw)<=maximum,'calendar_source_size_invalid')
    return raw


SOURCES=json.loads((ROOT/'calendars/sources.json').read_bytes())['calendars']


def stable_record(record):
    return {k:v for k,v in record.items() if k not in ('sources','evidenceHash')}


def accept(old, candidate, *, allow_unknown=False):
    require(allow_unknown or not candidate['unknownDates'],'candidate_contains_unverified_sessions')
    if old:
        # Calendar name wording is not a session change. Existing dates may be
        # added only in the future; deletion/retroactive change is held.
        require(set(old['holidays'])<=set(candidate['holidays']),'candidate_removes_holiday')
        require(set(old['overrides'])<=set(candidate['overrides']),'candidate_removes_special_session')
        for day,clocks in old['overrides'].items():
            require(candidate['overrides'][day]==clocks,'candidate_changes_existing_session')
        require(set(old['unknownDates'])<=set(candidate['unknownDates'])|set(candidate['holidays'])|set(candidate['overrides']),'candidate_silently_resolves_unknown_session')
    return candidate


def registered_transfer(fetch, url, info):
    if fetch is source_get and venue_transport.eligible(url):
        return venue_transport.transfer(fetch,url,info)
    return fetch_retry(fetch,url)


def sync(root=ROOT, *, now=None, force=False, recovery=False, fetch=source_get):
    now=now or datetime.now(ZoneInfo('Asia/Shanghai'))
    index=json.loads((root/'calendars/current.json').read_bytes())
    raw=(root/index['path']).read_bytes();current=validate(raw)
    require(current['revision']==index['sha256'],'current_calendar_digest_mismatch')
    bundle=deepcopy(current['data'])
    hp=root/'calendars/health.json'
    health=json.loads(hp.read_text()) if hp.exists() else {'schemaVersion':1,'calendars':{}}
    active={}; discoveries={}
    for key,cal in bundle['calendars'].items():
        state=health['calendars'].get(key,{})
        spec=SOURCES.get(key,{'adapter':'source-monitor','urls':list(dict.fromkeys(s for r in cal['years'].values() for s in r['sources']))})
        policy={**state,'capability':spec.get('capability',state.get('capability')),
                'automaticFutureOnly':spec.get('automaticFutureOnly',False)}
        due,reason=should_check(cal,policy,now,force,adapter=spec['adapter'] if spec.get('publishEnabled',True) else 'source-monitor',recovery=recovery)
        if not due:continue
        retained=[u for u in state.get('discovery',{}).get('urls',[]) if isinstance(u,str)
                  and any(re.fullmatch(p,u) for p in spec.get('documentPatterns',[]))]
        if retained:spec={**spec,'urls':list(dict.fromkeys(spec['urls']+retained))}
        if spec.get('yearQuery'):
            suffix = (lambda y:'?search_bas_yy='+str(y)) if spec.get('yearParameter') else (lambda y:'&date='+str(y)+'0101')
            spec={**spec,'urls':[url+suffix(year) for year in (now.year,now.year+1) for url in spec['urls']]}
        if spec.get('discoveryConfig'):
            try:
                body,_=fetch_retry(fetch,spec['discoveryConfig'])
                spec={**spec,'discoveryUrls':spec.get('discoveryUrls',[])+[sgx_cms_url(body)]}
            except Exception as exc:discoveries[key]={'status':'unavailable','reason':'public_cms_config:'+type(exc).__name__}
        for listing in spec.get('discoveryUrls', []):
            try:
                raw_listing,_ = fetch_retry(fetch,listing); html = source_text(raw_listing)
                if key=='CN_EQ':
                    # Use the named annual notices only, not a one-off holiday page.
                    html=re.sub(r'(?<=20\d)\s+(?=\d年)','',html)
                found=discover_documents(html,listing,spec.get('documentPatterns',[]),label_pattern=spec.get('discoveryLabelPattern','holiday'))
                if key=='CN_EQ':
                    if listing==SZSE_GENERAL:
                        found=sorted(set(found+szse_script_notices(html,listing,now.date())))
                    found=[u for u in found if urlparse(u).hostname==urlparse(listing).hostname
                           and re.search(r'(?:c_|t)('+str(now.year-1)+'|'+str(now.year)+r')\d{4}_',u)]
                if key=='SGX_NIKKEI':
                    found=[u for u in found if re.search(r'SGX%20Calendar%20('+str(now.year)+'|'+str(now.year+1)+r')(?:_[0-9]+)?\.pdf$',u)]
                spec = {**spec, 'urls':list(dict.fromkeys(spec['urls']+found))}
                retained=sorted(set(retained+found))
                discoveries[key] = {'status':'ok', 'documents':len(set(found)), 'urls':retained, 'listingUrl':listing,'sha256':hashlib.sha256(raw_listing).hexdigest()}
            except Exception as exc:
                discoveries.setdefault(key,{'status':'unavailable','urls':retained}).setdefault('failedListings',{})[listing]=type(exc).__name__
        if key=='CN_EQ':
            # Search only missing annual years; official notice dates, not search snippets,
            # are still parsed and matched independently by mainland_pair.
            searches=[]
            for year in (now.year,now.year+1):
                if str(year) in cal['years']:continue
                start=max(date(year-1,1,1),now.date()-timedelta(days=90))
                query=sse_annual_query(year,start,now.date())
                try:
                    raw_query,_=fetch_retry(fetch,query)
                    found=sse_annual_notices(source_text(raw_query),query)
                    spec={**spec,'urls':list(dict.fromkeys(spec['urls']+found))}
                    retained=sorted(set(retained+found))
                    searches.append({'url':query,'status':'ok','documents':found,
                                     'sha256':hashlib.sha256(raw_query).hexdigest()})
                except Exception as exc:
                    searches.append({'url':query,'status':'unavailable','reason':type(exc).__name__})
            if searches:
                discoveries.setdefault(key,{'status':'ok' if any(r['status']=='ok' for r in searches) else 'unavailable'})
                discoveries[key].update({'urls':retained,'sseSearches':searches})
        if spec['adapter']=='china-futures-consensus':
            groups={v:list(dict.fromkeys([u]+spec.get('venueAlternatives',{}).get(v,[]))) for v,u in zip(('SHFE','INE','DCE','CZCE','GFEX'),spec['urls'])}
            for rule in spec.get('venueDiscovery',[]):
                retained=[u for u in state.get('venueSourceUrls',{}).get(rule['venue'],[]) if isinstance(u,str)
                          and any(re.fullmatch(p,u) for p in rule['documentPatterns'])]
                groups[rule['venue']]=list(dict.fromkeys(groups[rule['venue']]+retained))
            discovery=[]
            for rule in spec.get('venueDiscovery',[]):
                for listing in rule['urls']:
                    info={}
                    try:
                        body,_=registered_transfer(fetch,listing,info)
                        found=discover_documents(source_text(body),listing,rule['documentPatterns'],label_pattern=rule['labelPattern'])
                        groups[rule['venue']]=list(dict.fromkeys(groups[rule['venue']]+found))
                        discovery.append({**info,'venue':rule['venue'],'url':listing,'status':'ok','documents':found,'sha256':hashlib.sha256(body).hexdigest()})
                    except Exception as exc:discovery.append({**info,'venue':rule['venue'],'url':listing,'status':'unavailable','reason':type(exc).__name__})
            # Hosting a different venue's circular does not establish an
            # independent vote. Never replay its legacy cache under the host.
            for venue, candidates in groups.items():
                groups[venue]=[url for url in candidates if url not in spec.get('crossPostedNotices',{})]
            spec={**spec,'venueUrls':groups,'urls':list(dict.fromkeys(spec['urls']+[u for group in groups.values() for u in group]))}
            if discovery:discoveries[key]={'venues':discovery}
        active[key]=(spec,reason)
    urls=sorted({url for spec,_ in active.values() for url in spec['urls']})
    def fetch_one(url):
        info={}
        try:
            body,attempts=registered_transfer(fetch,url,info)
            decoded=source_text(body,url)
            require('当前正在对访问请求进行人机识别检测' not in Page(decoded).plain(),
                    'official_source_human_verification_required')
            result={**info,'status':'ok','sha256':hashlib.sha256(body).hexdigest(),'text':decoded,'attempts':attempts}
            if urlparse(url).hostname in ('www.bseindia.com','beta.bseindia.com'):
                titles=re.findall(r'<title[^>]*>(.*?)</title>',decoded,re.S|re.I)
                result['formatHints']={'title':Page(titles[0]).plain()[:100] if titles else None,
                    'annualHeadingPresent':bool(re.search(r'Trading\s+Holidays\s+for',Page(decoded).plain(),re.I)),
                    'scripts':[u for u in re.findall(r'<script[^>]+src=["\']([^"\']+)',decoded,re.I) if 'holiday' in u.lower() or 'main' in u.lower()][:3]}
                if result['formatHints']['annualHeadingPresent']:
                    result['formatHints']['annualDateRows']=[row for row in Page(decoded).rows
                        if any(re.search(r'\b\d{2}-[A-Za-z]{3}-\d{2}\b',cell) for cell in row)][:24]
                elif '/Equity_Master_Circular' in url:
                    obj=json.loads(decoded)
                    result['formatHints']['tableRows']=[row for table in obj['tables'] for row in table][:24]
            return url,result
        except Exception as exc:
            result={**info,'status':'unavailable','reason':type(exc).__name__}
            code=getattr(exc,'code',None)
            if type(code) is int and 100<=code<=599:result['httpStatus']=code
            if isinstance(exc,ValueError) and re.fullmatch(r'[a-zA-Z0-9_:-]{1,120}',str(exc)):
                result['detail']=str(exc)
            return url,result
    with ThreadPoolExecutor(max_workers=4) as pool:results=dict(pool.map(fetch_one,urls))
    changed=[];checked=[]
    for key,(spec,reason) in active.items():
        records=[results[u] for u in spec['urls']]
        original_years=deepcopy(bundle['calendars'][key]['years'])
        state={'lastAttemptAt':now.isoformat(timespec='seconds'),'cadence':reason,
               'adapter':spec['adapter'],'sourceResults':[{k:v for k,v in r.items() if k!='text'}|{'url':u} for u,r in zip(spec['urls'],records)]}
        def inspect_source(url):
            if url not in results:
                _,results[url]=fetch_one(url)
            reply=results[url]
            if not any(r['url']==url for r in state['sourceResults']):
                state['sourceResults'].append({k:v for k,v in reply.items() if k!='text'}|{'url':url})
            return reply
        if spec.get('capability'):state['capability']=spec['capability']
        state['automaticFutureOnly']=spec.get('automaticFutureOnly',False)
        if spec.get('venueUrls'):state['venueSourceUrls']=spec['venueUrls']
        if key in discoveries:state['discovery']=discoveries[key]
        # A failed attempt must not erase the last successful source/verification
        # timestamps. They are distinct from this attempt and from content age.
        previous=health['calendars'].get(key,{})
        for field in ('lastSourceSuccessAt','lastVerifiedAt','referenceValidFrom','referenceValidThrough','referenceProvider','evidenceLevel'):
            if previous.get(field):state[field]=previous[field]
        try:
            uncertainty_only=key=='A50_CFD' and spec['adapter']=='blocked-a50-provider' and bool(spec.get('uncertaintyFrom'))
            if spec['adapter'].startswith('blocked-') and not uncertainty_only:
                from calendar_adapters import guarded_source
                guarded_source(spec['adapter'], [r.get('text','') for r in records])
            if spec['adapter'] not in ('china-pair','euronext-paris','cme-globex-affected-days','b3-equities-annual','a50-cfd-reference','china-futures-consensus','bse-equities-annual','sgx-nikkei-vector','hkex-securities-pdf','twse-pair','krx-public-form','us-pair'):
                require(all(r['status']=='ok' for r in records),'official_source_unavailable')
            if uncertainty_only:
                from calendar_adapters import a50_unknown_provider_calendar
                candidates=a50_unknown_provider_calendar(bundle['calendars'][key],records[0]['text'],spec['uncertaintyFrom'])
                state['uncertaintyFrom']=spec['uncertaintyFrom']
                state['sourceMode']='provider_uncertainty_policy'
            elif spec['adapter']=='a50-cfd-reference':
                from calendar_a50 import (reference_schedule,apply_reference,save_reference_cache,
                                          load_reference_cache,normalize_sg_holiday_html,normalize_au_holiday_html,
                                           normalize_ca_holiday_html,normalize_uk_holiday_html,load_reviewed_reference)
                require(records[0]['status']=='ok' and records[2]['status']=='ok','a50_identity_or_contract_source_unavailable')
                identity=records[0]['text'];contracts=records[2]['text']
                alternate=spec.get('holidayAlternativeUrl')
                alternatives=([alternate] if alternate else [])+spec.get('holidayAdditionalUrls',[])
                alternate_urls=[[spec['urls'][0],url,spec['urls'][2]] for url in alternatives]
                reference=None;primary_rejection=None
                selected_urls=spec['urls'];holiday=records[1];holiday_html=holiday.get('text','')
                if holiday['status']=='ok':
                    try:reference=reference_schedule(identity,holiday_html,contracts,now.date())
                    except ValueError as exc:
                        # Only an expired rolling table may try the alternate.
                        # An identity/format/conflict error remains fail-closed.
                        if not alternate or str(exc) not in ('a50_reference_stale_or_disordered_table',
                                                              'a50_reference_date_outside_rolling_window'):raise
                        primary_rejection=str(exc);state['primaryReferenceRejected']=primary_rejection
                backup_records={}
                # A valid but shorter CN table can lag the next month's SG rows.
                # Prefer longer day coverage only when every overlapping day agrees.
                if reference is None or date.fromisoformat(reference['end'])<=now.date()+timedelta(days=30):
                    for url,source_urls in zip(alternatives,alternate_urls):
                        _,backup=fetch_one(url);backup_records[url]=backup
                        state['sourceResults'].append({k:v for k,v in backup.items() if k!='text'}|{'url':url})
                        if backup['status']!='ok':continue
                        normalizers={
                            '/en-sg/':normalize_sg_holiday_html,
                            '/en-au/':normalize_au_holiday_html,
                            '/en-ca/':normalize_ca_holiday_html,
                            '/en-uk/':normalize_uk_holiday_html,
                        }
                        region=next((p for p in normalizers if urlparse(url).path.startswith(p)),None)
                        require(region is not None,'a50_reference_region_unregistered')
                        normalizer=normalizers[region]
                        try:
                            normalized=normalizer(backup['text'],now.date())
                            proposed=reference_schedule(identity,normalized,contracts,now.date())
                        except ValueError as exc:
                            if str(exc) not in ('a50_reference_stale_or_disordered_table','a50_reference_date_outside_rolling_window'):raise
                            state.setdefault('rejectedReferenceUrls',{})[url]=str(exc);continue
                        if reference is not None:
                            until=min(reference['end'],proposed['end'])
                            dates=reference['exceptions'].keys() | proposed['exceptions'].keys()
                            require(all(reference['exceptions'].get(d,'NORMAL')==proposed['exceptions'].get(d,'NORMAL')
                                        for d in dates if reference['start']<=d<=until),'a50_regional_holiday_conflict')
                            if proposed['end']<=reference['end']:continue
                        reference=proposed;holiday_html=normalized
                        selected_urls=source_urls;holiday=backup;break
                if reference is not None:
                    save_reference_cache(root,identity,holiday_html,contracts,
                                         [records[0]['sha256'],holiday['sha256'],records[2]['sha256']],selected_urls,now)
                    state['verifiedSourceUrls']=selected_urls
                    state['referenceSourceUrl']=selected_urls[1]
                else:
                    if primary_rejection:raise ValueError(primary_rejection)
                    try:
                        reference,proof=load_reference_cache(root,identity,contracts,records[2]['sha256'],spec['urls'],now,
                                                              alternate_urls=alternate_urls)
                    except (ValueError,OSError) as cache_error:
                        digest=spec.get('reviewedHolidaySha256')
                        # Both holiday sources must have failed transport.
                        # Do not mask reachable but conflicting/changed pages.
                        if not (isinstance(digest,str) and re.fullmatch('[0-9a-f]{64}',digest)
                                and alternate and records[1]['status']=='unavailable'
                                and alternatives and all(backup_records.get(url,{}).get('status')=='unavailable' for url in alternatives)
                                and (root/'calendars/a50-reviewed'/(digest+'.json')).is_file()):raise
                        reference,proof=load_reviewed_reference(root,digest,identity,contracts,spec['urls'],alternate,now)
                        state['reviewedHolidayReference']=proof
                        state['cacheRejection']=str(cache_error)[:120]
                    else:
                        state['referenceCache']=proof
                        state['referenceSourceUrl']=proof['holidaySourceUrl']
                    state['verifiedSourceUrls']=proof['verifiedSourceUrls']
                    state['recoverableSourceFailure']=True
                candidates=apply_reference(bundle['calendars'][key],reference,now.date())
                state.update(sourceMode='reviewed_third_party_cfd_reference' if state.get('reviewedHolidayReference') else 'third_party_cfd_reference',evidenceLevel='third_party_reference',
                             referenceProvider=reference['provider'],referenceValidFrom=reference['start'],
                             referenceValidThrough=reference['end'],providerScheduleVerified=False)
            elif spec['adapter']=='china-pair':
                from calendar_rollover import mainland_pair
                candidates=mainland_pair(spec['urls'],records,now.date(),state)
            elif spec['adapter']=='us-pair':
                require(records[0]['status']=='ok','nyse_official_source_unavailable')
                first=parse_nyse(records[0]['text'])
                nasdaq_by_year={};nasdaq_urls={}
                if records[1]['status']=='ok':
                    try:
                        primary=parse_nasdaq(records[1]['text'])
                    except ValueError as exc:
                        state['nasdaqPrimaryRejected']=str(exc)[:150]
                        primary={}
                    for year,new in primary.items():
                        nasdaq_by_year[year]=new;nasdaq_urls[year]=spec['urls'][1]
                alt=spec.get('nasdaqAlternativeUrl')
                if alt and (records[1]['status']!='ok' or not set(first).intersection(nasdaq_by_year)
                            or str(now.year+1) not in nasdaq_by_year):
                    _,backup=fetch_one(alt)
                    state['sourceResults'].append({k:v for k,v in backup.items() if k!='text'}|{'url':alt})
                    if backup['status']=='ok':
                        try:
                            parsed=parse_nasdaq_market_activity(backup['text'])
                        except ValueError as exc:
                            state['alternativeValidation']=[{'url':alt,'status':'held','reason':str(exc)[:150]}]
                        else:
                            for year,new in parsed.items():
                                if year in nasdaq_by_year:
                                    require(stable_us_dates(nasdaq_by_year[year])==stable_us_dates(new),'nasdaq_official_sources_conflict')
                                else:
                                    nasdaq_by_year[year]=new;nasdaq_urls[year]=alt
                candidates={}
                state['verifiedSourceUrlsByYear']={}
                for year in first.keys() & nasdaq_by_year.keys():
                    require(stable_us_dates(first[year])==stable_us_dates(nasdaq_by_year[year]),'us_official_sources_conflict')
                    candidates[year]=first[year]
                    state['verifiedSourceUrlsByYear'][year]=[spec['urls'][0],nasdaq_urls[year]]
                require(bool(candidates),'us_matching_annual_sources_missing')
                state['verifiedSourceUrls']=sorted({u for values in state['verifiedSourceUrlsByYear'].values() for u in values})
            elif spec['adapter']=='jpx-annual':
                candidates=parse_jpx(records[0]['text'])
            elif spec['adapter']=='twse-pair':
                from calendar_twse import pair
                candidates={};unpublished=[];failed={};verified={};cached={}
                for i in range(0,len(records),2):
                    year=re.search(r'&date=(20\d{2})0101$',spec['urls'][i])[1]
                    try:
                        first,proofs=pair(root,spec['urls'][i:i+2],records[i:i+2],year,now,parse_twse)
                        if not first:unpublished.append(year);continue
                        candidates[year]=first[year];verified[year]=spec['urls'][i:i+2]
                        if proofs:cached[year]=proofs
                    except (ValueError,KeyError,TypeError,OSError) as exc:failed[year]=str(exc)[:150]
                state.update(unpublishedYears=unpublished,failedSourceYears=failed,verifiedSourceUrlsByYear=verified,
                             twseCachedSourceProofsByYear=cached)
                require(bool(candidates),'twse_no_published_years')
            elif spec['adapter']=='lse-annual':candidates=parse_lse(records[0]['text'])
            elif spec['adapter'] in ('xetra-annual','euronext-paris'):
                from calendar_rollover import apply_europe
                require(records[0]['status']=='ok','europe_annual_source_unavailable')
                candidates=(parse_xetra if key=='DE_EQ' else parse_euronext_paris)(records[0]['text'])
                state['verifiedSourceUrls']=[spec['urls'][0]]
                apply_europe(key,candidates,original_years,spec,now.date(),inspect_source,state)
                for year,row in candidates.items():
                    # A coarse annual table must not erase a previously verified half-day.
                    for d,clock in original_years.get(year,{}).get('overrides',{}).items():
                        if d in row['unknownDates'] and clock.get('halfDay') and 'closeMinute' in clock:
                            row['unknownDates'].remove(d)
                            row['overrides'][d]=clock
                            state.setdefault('verifiedSourceUrlsByYear',{})[year]=original_years[year]['sources']
            elif spec['adapter']=='hkex-securities-pdf':
                from calendar_adapters import parse_hkex
                hours=next((r['text'] for u,r in zip(spec['urls'],records) if 'Securities-Market?' in u and r['status']=='ok'),None)
                require(hours is not None,'hkex_half_day_hours_source_unavailable')
                candidates={}
                for u,r in zip(spec['urls'],records):
                    if '.pdf' not in u or r['status']!='ok':continue
                    parsed=parse_hkex(r['text'],hours)
                    for year,new in parsed.items():
                        require(year not in candidates or stable_record(candidates[year])==stable_record(new),'hkex_annual_sources_conflict')
                        candidates[year]=new
                require(bool(candidates),'hkex_annual_sources_unavailable')
            elif spec['adapter']=='b3-equities-annual':
                from calendar_adapters import parse_b3, parse_b3_circular
                candidates={}
                invalid_html_years=set()
                if records[0]['status']=='ok':
                    try:
                        candidates=parse_b3(records[0]['text'])
                    except ValueError as exc:
                        headings=re.findall(r'<h2[^>]*>\s*Market Calendar (20\d{2})',records[0]['text'])
                        invalid_html_years={max(headings)} if headings else {str(now.year),str(now.year+1)}
                        state['failedSourceYears']={y:str(exc)[:140] for y in invalid_html_years}
                else:
                    state['failedSourceYears']={'annualHtml':'b3_annual_html_unavailable'}
                by_year={year:[spec['urls'][0]] for year in candidates}
                if now.year <= 2027 and len(records)>1 and '2027' not in invalid_html_years:
                    circular=records[1]
                    try:
                        require(circular['status']=='ok', 'b3_circular_unavailable')
                        reviewed=parse_b3_circular(circular['text'],circular['sha256'])
                        annual=candidates.get('2027')
                        if annual:
                            require(set(annual['holidays'])==set(reviewed['holidays'])
                                    and annual['overrides']=={'2027-02-10':{'openMinute':780}},
                                    'b3_annual_circular_conflict')
                        candidates['2027']=reviewed
                        by_year.setdefault('2027',[]).append(spec['urls'][1])
                    except ValueError as exc:
                        candidates.pop('2027',None)
                        state.setdefault('failedSourceYears',{})['2027']=str(exc)
                lookup={}
                for y in (now.year,now.year+1):
                    year=str(y)
                    if year in invalid_html_years:continue
                    if y==now.year and year in candidates and year!='2027':continue
                    listing=b3_listing(y)
                    try:
                        listing_record=inspect_source(listing)
                        require(listing_record['status']=='ok','b3_index_unavailable')
                        found=b3_notices(listing_record['text'],y,now.date())
                        if not found:
                            lookup[year]={'status':'no_matching_notice','index':listing}
                            continue
                        notice=found[0]
                        lookup[year]={'status':'candidate_requires_review','index':listing,'pdf':notice[0],
                                      'issued':notice[2].isoformat(),'circular':notice[1]}
                        pdf=inspect_source(notice[0])
                        require(pdf['status']=='ok','b3_pdf_unavailable')
                        new=parse_b3_circular(pdf['text'],pdf['sha256'],notice)
                        existing=candidates.get(year) or original_years.get(year)
                        if existing:
                            require(set(existing['holidays'])==set(new['holidays']) and
                                    set(existing['overrides'])==set(new['overrides']) and
                                    all(all(new['overrides'][d].get(k)==v for k,v in clocks.items())
                                        for d,clocks in existing['overrides'].items()),'b3_annual_circular_conflict')
                        candidates[year]=new
                        by_year[year]=list(dict.fromkeys(by_year.get(year,[])+[notice[0]]))
                        lookup[year]['status']='verified_official_circular'
                        if year in state.get('failedSourceYears',{}):del state['failedSourceYears'][year]
                    except (ValueError,KeyError,TypeError) as exc:
                        lookup.setdefault(year,{'index':listing})['reason']=str(exc)[:140]
                        lookup[year].setdefault('status','source_unavailable' if str(exc)=='b3_index_unavailable'
                                                else 'index_requires_review')
                        state.setdefault('failedSourceYears',{})[year]=str(exc)[:140]
                        if (year not in original_years or lookup[year]['status']!='source_unavailable'
                                or 'conflict' in str(exc)):
                            candidates.pop(year,None)
                state['circularDiscovery']=lookup
                require(bool(candidates), 'b3_no_verified_annual_source')
                state['verifiedSourceUrlsByYear']=by_year
            elif spec['adapter']=='ice-brent-pdf':
                from calendar_adapters import parse_ice_brent
                pending={}
                candidates=parse_ice_brent(records[0]['text'],records[0]['sha256'],pending)
                if pending:state['failedSourceYears']=pending
                for year in pending:
                    if year in original_years and any(d.startswith(year+'-12-') for d in original_years[year]['overrides']):
                        candidates.pop(year,None)
                state['appendixVerifiedYears']=sorted(set(candidates)-set(pending))
                require(bool(candidates) or pending,'ice_annual_schedule_missing')
            elif spec['adapter']=='cme-globex-affected-days':
                from calendar_adapters import parse_cme_affected_days
                require(records[0]['status']=='ok', 'cme_annual_unavailable')
                candidates=parse_cme_affected_days(records[0]['text'])
                evidence={year:[spec['urls'][0]] for year in candidates}
                for url,days in cme_queries(candidates,now.date()):
                    record=inspect_source(url)
                    start=days[0].isoformat()
                    try:
                        require(record['status']=='ok','cme_product_source_unavailable')
                        require('in U.S. Central Time unless otherwise stated' in Page(records[0]['text']).plain(),
                                'cme_source_timezone_unverified')
                        windows=cme_product_windows(record['text'],days,url)
                        for d,groups in windows.items():
                            previous_window=original_years.get(d[:4],{}).get('specialSessions',{}).get(d)
                            require(previous_window is None or previous_window==groups,'cme_published_window_conflict')
                    except (ValueError,KeyError,TypeError,AttributeError) as exc:
                        state.setdefault('failedProductWindows',{})[start]=str(exc)[:120]
                        state.setdefault('productWindowDiagnostics',{})[start]={
                            'dates':[d.isoformat() for d in days], 'sourceSha256':record.get('sha256'),
                            'sourceUrl':url, 'reason':str(exc)[:120], **getattr(exc,'transition',{})}
                        continue
                    for d,groups in windows.items():
                        candidates[d[:4]].setdefault('specialSessions',{})[d]=groups
                        if url not in evidence[d[:4]]:evidence[d[:4]].append(url)
                    state.setdefault('verifiedProductWindows',{})[start]=sorted(windows)
                state['verifiedSourceUrlsByYear']=evidence
            elif spec['adapter']=='krx-public-form':
                from calendar_adapters import parse_krx
                candidates={};unpublished=[];failed={};verified={}
                for u,r in zip(spec['urls'],records):
                    year=parse_qs(urlparse(u).query)['search_bas_yy'][0]
                    try:
                        require(r['status']=='ok','krx_year_transport_unavailable')
                        parsed=parse_krx(r['text'],year)
                        if not parsed:unpublished.append(year)
                        else:verified[year]=[u];candidates.update(parsed)
                    except (ValueError,KeyError,TypeError) as exc:failed[year]=str(exc)[:150]
                state.update(unpublishedYears=unpublished,failedSourceYears=failed,verifiedSourceUrlsByYear=verified)
                require(bool(candidates),'krx_published_annual_data_missing')
            elif spec['adapter']=='china-futures-consensus':
                from calendar_adapters import parse_venue_notice,reviewed_china_futures,check_china_schedule,notice_binding
                parsed={};state['venueValidation']={};reviewed=[];cached=[]
                for venue,venue_urls in spec['venueUrls'].items():
                    annual={};night_by_year={};proofs=[];failures=[];conflict=False;live_succeeded=False
                    for u in venue_urls:
                        r=results[u]
                        try:
                            if r['status']=='ok':
                                data,night=parse_venue_notice(spec,venue,u,r['text'])
                                mode='parsed';proof={'mode':'live_parse','sourceUrl':u,'sourceSha256':r['sha256']}
                            else:
                                try:
                                    data,night,proof=load_venue_cache(root,venue,u,now);mode='validated_source_cache'
                                except (ValueError,KeyError,OSError,TypeError):
                                    data,night,proof=reviewed_china_futures(root,spec,venue,u,now);mode='reviewed_fallback'
                            bound,_=notice_binding(spec,venue,u)
                            require(not bound or list(data)==[bound],'china_notice_year_mismatch')
                            for year,record in data.items():
                                check_china_schedule(year,record,night,venue)
                                if int(year)<now.year:continue
                                if year in annual:
                                    require(annual[year]['holidays']==record['holidays'] and night_by_year[year]==night,
                                            'china_same_venue_sources_conflict')
                                annual[year]=record;night_by_year[year]=night
                            if mode=='parsed' and any(int(y)>=now.year for y in data):
                                live_succeeded=True
                            proofs.append({'url':u,'status':mode,'years':sorted(data),**proof})
                        except (ValueError,KeyError,TypeError,OSError) as exc:
                            conflict=conflict or str(exc)=='china_same_venue_sources_conflict'
                            failures.append({'url':u,'reason':str(exc)[:150]})
                    # A format change on a freshly read page is not repaired by
                    # that page's old cache. An independently parsed alternative
                    # can establish the venue's current facts.
                    fresh_invalid=any(results[f['url']]['status']=='ok' for f in failures)
                    # A live malformed registered annual notice cannot be
                    # hidden by a successful parse for a different year.
                    invalid_pinned=any(results[f['url']]['status']=='ok' and
                                       notice_binding(spec,venue,f['url'])[0] in
                                       (str(now.year),str(now.year+1)) for f in failures)
                    if not annual or conflict or invalid_pinned or fresh_invalid and not live_succeeded:
                        state['venueValidation'][venue]={'status':'held','failures':failures};continue
                    for proof in proofs:
                        if proof['status']=='parsed' and len(proof['years'])==1 and proof['years'][0] in annual:
                            y=proof['years'][0]
                            save_venue_cache(root,venue,proof['url'],proof['sourceSha256'],
                                             {y:annual[y]},night_by_year[y],now)
                    fresh_years={y for p in proofs if p['status']=='parsed' for y in p['years'] if y in annual}
                    cached_years={y for p in proofs if p['status']=='validated_source_cache' for y in p['years'] if y in annual}-fresh_years
                    reviewed_years={y for p in proofs if p['status']=='reviewed_fallback' for y in p['years'] if y in annual}-fresh_years-cached_years
                    if reviewed_years:reviewed.append(venue)
                    if cached_years:cached.append(venue)
                    state['venueValidation'][venue]={'status':'parsed' if live_succeeded else 'validated_source_cache' if venue in cached else 'reviewed_fallback',
                        'years':sorted(annual),'liveYears':sorted(fresh_years),'cachedYears':sorted(cached_years),'reviewedYears':sorted(reviewed_years),
                        'sources':proofs,'failures':failures,'nightSuspensionDates':sorted(set(d for n in night_by_year.values() for d in n))}
                    evidence={'schemaVersion':1,'venue':venue,'sources':proofs,'calendars':annual,'nightSuspensionDates':night_by_year}
                    evidence_raw=canonical(evidence);digest=hashlib.sha256(evidence_raw).hexdigest()
                    path=root/'calendars/evidence/CN_FUTURES'/venue/(digest+'.json');path.parent.mkdir(parents=True,exist_ok=True)
                    if not path.exists():path.write_bytes(evidence_raw)
                    state['venueValidation'][venue]['evidenceSha256']=digest
                    parsed[venue]=(annual,night_by_year)
                if reviewed:state['reviewedFallbackVenues']=reviewed
                if cached:state['cachedVenues']=cached
                state['missingVenuesByYear']={str(y):[v for v in spec['venueUrls']
                    if v not in parsed or str(y) not in parsed[v][0]] for y in (now.year,now.year+1)}
                require(len(parsed)==5,'china_five_venue_complete_sources_required')
                years=set.intersection(*(set(data) for data,_ in parsed.values()))
                require(bool(years),'china_five_venue_matching_years_required')
                candidates={};state['nightSuspensionDatesByYear']={}
                for year in sorted(years):
                    first=parsed['SHFE'][0][year]
                    require(all(data[year]['holidays']==first['holidays'] for data,_ in parsed.values()),'china_five_venue_holidays_conflict')
                    night=parsed['SHFE'][1][year]
                    require(all(parsed[v][1][year]==night for v in ('INE','DCE','CZCE')),'china_futures_night_rules_conflict')
                    urls_for_year=[p['url'] for v in state['venueValidation'].values()
                                   for p in v['sources'] if year in p['years']]
                    require(len(set(urls_for_year))==len(urls_for_year),'china_duplicate_venue_source')
                    state.setdefault('verifiedSourceUrlsByYear',{})[year]=urls_for_year
                    candidates[year]=first;state['nightSuspensionDatesByYear'][year]=night
                state['nightSuspensionDates']=sorted(set(d for n in state['nightSuspensionDatesByYear'].values() for d in n))
                state['sourceModesByYear']={y:{v:('live' if y in row['liveYears'] else
                        'cache' if y in row['cachedYears'] else 'reviewed')
                        for v,row in state['venueValidation'].items()} for y in sorted(years)}
                if reviewed:state['sourceMode']='mixed_live_and_reviewed'
                if cached:
                    state['sourceMode']='mixed_live_cached_and_reviewed' if reviewed else 'mixed_live_and_validated_cache'
                state.setdefault('sourceMode','live_official_consensus')
            elif spec['adapter']=='sgx-cash-source-monitor':
                verify_sgx_cash_monitor(records)
                # SGX's landing page serves unsupported-browser HTML in CI.
                # Use its separately published Rulebook for official trading hours,
                # MOM for statutory holidays and POEMS as an independent witness
                # for the three previously verified 2026 half-day dates.
                # This is not a new-year SGX holiday parser: never auto-publish.
                state.update(status='verified_no_change',
                    sourceMode='official_sgx_hours_mom_holidays_broker_2026_half_day_crosscheck',
                    evidenceLevel='secondary_confirmation_of_half_day_dates',
                    lastVerifiedAt=now.isoformat(timespec='seconds'))
                candidates={}
            elif spec['adapter']=='saudi-exchange-annual':
                from calendar_adapters import parse_saudi
                candidates=parse_saudi(records[0]['text'],now.year)
            elif spec['adapter']=='bse-equities-annual':
                from calendar_adapters import parse_bse,parse_bse_master,parse_bse_notice
                from calendar_pdf import bse_notice_id
                candidates={};verified=[];state['alternativeValidation']=[]
                state['verifiedSourceUrlsByYear']={}
                for u,r in zip(spec['urls'],records):
                    try:
                        require(r['status']=='ok','official_source_unavailable')
                        parsed=(parse_bse_notice(r['text']) if bse_notice_id(u) else
                                parse_bse_master(r['text']) if '/Equity_Master_Circular' in u else parse_bse(r['text']))
                        for year,record in parsed.items():
                            require(year not in candidates or (set(candidates[year]['holidays'])==set(record['holidays'])
                                    and candidates[year]['overrides']==record['overrides']
                                    and set(candidates[year]['unknownDates'])==set(record['unknownDates'])), 'bse_official_sources_conflict')
                            candidates[year]=record
                            state['verifiedSourceUrlsByYear'].setdefault(year,[]).append(u)
                        verified.append(u)
                        state['alternativeValidation'].append({'url':u,'status':'parsed','years':sorted(parsed)})
                    except (ValueError,KeyError,TypeError) as exc:
                        if str(exc)=='bse_official_sources_conflict':raise
                        state['alternativeValidation'].append({'url':u,'status':'held','reason':str(exc)[:150]})
                require(bool(candidates),'bse_official_equity_annual_table_unavailable')
                state['verifiedSourceUrls']=verified
            elif spec['adapter']=='sgx-nikkei-vector':
                from calendar_adapters import parse_sgx
                candidates={};verified=[]
                for u,r in zip(spec['urls'],records):
                    if r['status']!='ok':continue
                    parsed=parse_sgx(r['text'])
                    for year,new in parsed.items():
                        require(year not in candidates or stable_record(candidates[year])==stable_record(new),'sgx_annual_sources_conflict')
                        candidates[year]=new
                    verified.append(u)
                require(bool(candidates),'sgx_complete_annual_sources_unavailable')
                state['verifiedSourceUrls']=verified
            else:
                state['status']='source_checked_format_requires_adapter'
                candidates={}
            held={}
            for year,new in candidates.items():
                if int(year)<now.year:continue
                new['sources']=state.get('verifiedSourceUrlsByYear',{}).get(year,state.get('verifiedSourceUrls',spec['urls']))
                old=bundle['calendars'][key]['years'].get(year)
                automatic=(spec.get('automaticFutureOnly') is True and spec.get('publishEnabled',True)
                           and not spec['adapter'].startswith('blocked-'))
                try:
                    require(spec.get('publishEnabled',True), spec.get('blockReason','first_live_validation_required'))
                    accept(old,new,allow_unknown=uncertainty_only or spec.get('capability') in ('annual_partial_sessions','rolling_third_party_reference') or spec['adapter'] in ('xetra-annual','euronext-paris'))
                    if old and set(old['holidays'])==set(new['holidays']) and old['overrides']==new['overrides'] and set(old['unknownDates'])==set(new['unknownDates']) and all(old.get('specialSessions',{}).get(d)==v for d,v in new.get('specialSessions',{}).items()):continue
                    if old:
                        additions=(set(new['holidays'])-set(old['holidays']))|(set(new['overrides'])-set(old['overrides']))|(set(new['unknownDates'])-set(old['unknownDates']))
                        require(all(d>now.date().isoformat() for d in additions),'candidate_changes_past_dates')
                except ValueError as exc:
                    held[year]=str(exc)
                    proposal=deepcopy(current['data']);proposal['calendars'][key]['years'][year]=new
                    proposal_raw=canonical(proposal);proposal_snapshot=validate(proposal_raw)
                    path=root/'calendars/candidates'/ (proposal_snapshot['revision']+'.json')
                    path.parent.mkdir(parents=True,exist_ok=True)
                    if path.exists():require(path.read_bytes()==proposal_raw,'immutable_candidate_conflict')
                    else:path.write_bytes(proposal_raw)
                    from calendar_ops import impact
                    assessment=impact(current,proposal_snapshot,now.date())
                    (path.with_suffix('.impact.json')).write_bytes(canonical(assessment))
                    state.setdefault('candidateRevisions',{})[year]=proposal_snapshot['revision']
                    if not automatic:continue
                if automatic:
                    new=future_record(old,new,now.date())
                    proposal=deepcopy(bundle);proposal['calendars'][key]['years'][year]=new
                    from calendar_ops import impact
                    projected=validate(canonical(proposal))
                    assessment=impact(validate(canonical(bundle)),projected,now.date())
                    require(assessment['historicalChangedDays']==0,'automatic_calendar_must_preserve_history')
                    state.setdefault('automaticFutureYears',[]).append(year)
                    state['historyPreservedThrough']=now.date().isoformat()
                    if assessment['changedDays']==0:continue
                bundle['calendars'][key]['years'][year]=new;changed.append(key+':'+year)
            state['parsedYears']=[] if uncertainty_only else sorted(candidates)
            if uncertainty_only:state['unknownOnlyYears']=sorted(candidates)
            if spec['adapter']=='a50-cfd-reference':
                state['status']='published_third_party_reference' if any(c.startswith(key+':') for c in changed) else 'verified_third_party_reference'
                state['reason']='forex_com_cfd_reference_not_sina_provider_guarantee;bounded_by_published_holiday_window'
                if state.get('reviewedHolidayReference'):
                    state['reason']='reviewed_public_holiday_rows;both_live_holiday_sources_unavailable;not_sina_provider_guarantee'
                if held:state['heldYears']=held
            elif held:
                state['heldYears']=held
                if automatic:
                    state['status']='published_future_preserving_history' if any(c.startswith(key+':') for c in changed) else 'verified_future_preserving_history'
                else:state['status']='published_with_held_years' if any(c.startswith(key+':') for c in changed) else 'held_preserving_active_calendar'
                state['reason']='; '.join(y+':'+r for y,r in held.items())[:200]
            elif state.get('reviewedFallbackVenues'):
                state['status']='published_with_reviewed_fallback' if any(c.startswith(key+':') for c in changed) else 'verified_with_reviewed_fallback'
                state['reason']='year_bounded_official_notice_review_used_for:'+','.join(state['reviewedFallbackVenues'])
            elif state.get('twseCachedSourceProofsByYear'):
                state['status']='published_with_validated_cache' if any(c.startswith(key+':') for c in changed) else 'verified_with_validated_cache'
                state['reason']='twse_live_and_cached_official_language_consensus'
            elif state.get('cachedVenues'):
                state['status']='published_with_validated_cache' if any(c.startswith(key+':') for c in changed) else 'verified_with_validated_cache'
                state['reason']='bounded_previous_official_parse_used_for:'+','.join(state['cachedVenues'])
            elif uncertainty_only:
                state['status']='published_unknown_provider_calendar' if any(c.startswith(key+':') for c in changed) else 'preserving_unknown_provider_calendar'
                state['reason']='a50_provider_annual_schedule_unverified_future_dates_unknown'
            state.setdefault('status','verified_no_change' if not any(c.startswith(key+':') for c in changed) else 'published')
            degraded=bool(state.get('reviewedFallbackVenues') or state.get('cachedVenues') or
                          state.get('referenceCache') or state.get('reviewedHolidayReference') or state.get('failedSourceYears') or
                          state.get('twseCachedSourceProofsByYear'))
            if state.get('failedSourceYears'):
                state['status']='published_with_held_years' if any(c.startswith(key+':') for c in changed) else 'verified_with_held_years'
                state['reason']=('official_annual_document_requires_review' if key in ('BR_EQ','ICE_BRENT') and
                                 not any(r['status']=='unavailable' for r in state['sourceResults'])
                                 else 'independent_annual_source_failure')
            if state.get('failedProductWindows'):
                degraded=True
                state['reason']='cme_unverified_product_windows:'+','.join(state['failedProductWindows'])
            if state.get('failedProductWindows') or degraded and any(r['status']=='unavailable' for r in state['sourceResults']):
                state['recoverableSourceFailure']=True
            if not degraded and not uncertainty_only:state['lastSourceSuccessAt']=now.isoformat(timespec='seconds')
            if candidates and not uncertainty_only and not state.get('reviewedHolidayReference'):state['lastVerifiedAt']=now.isoformat(timespec='seconds')
        except (ValueError,KeyError,TypeError,UnicodeError,OSError) as exc:
            bundle['calendars'][key]['years']=original_years
            changed=[c for c in changed if not c.startswith(key+':')]
            state['status']='held_preserving_active_calendar';state['reason']=str(exc)[:200]
            state['recoverableSourceFailure']=(any(r['status']=='unavailable' for r in state['sourceResults'])
                or spec.get('automaticFutureOnly') and str(exc).startswith(('cme_', 'nyse_', 'nasdaq_', 'us_matching_')))
        if state.get('recoverableSourceFailure'):
            prior=previous.get('sourceFailureStreak',0)
            state['sourceFailureStreak']=(prior if type(prior) is int and prior>=0 else 0)+1
            state['sourceFailureSince']=previous.get('sourceFailureSince') or state['lastAttemptAt']
        else:state['sourceFailureStreak']=0
        health['calendars'][key]=state;checked.append(key)
    new_raw=canonical(bundle);snapshot=validate(new_raw)
    # The seed is canonical; checks alone never change the active revision.
    revision=snapshot['revision']
    if changed:
        from calendar_ops import impact
        assessment=impact(current,snapshot,now.date())
        require(assessment['historicalChangedDays']==0,'automatic_publication_changes_history')
        audit={'schemaVersion':1,'operation':'automatic-future-publication','at':now.isoformat(timespec='seconds'),
               'fromRevision':current['revision'],'toRevision':revision,'changedCalendars':changed,
               'impact':assessment,'sources':{k:health['calendars'][k] for k in checked if any(c.startswith(k+':') for c in changed)},'ledgerWrites':0}
        audit_raw=canonical(audit);audit_path=root/'calendars/operations/automatic'/(hashlib.sha256(audit_raw).hexdigest()+'.json')
        audit_path.parent.mkdir(parents=True,exist_ok=True)
        if audit_path.exists():require(audit_path.read_bytes()==audit_raw,'immutable_automatic_audit_conflict')
        else:audit_path.write_bytes(audit_raw)
        path='calendars/releases/'+revision+'.json'
        target=root/path
        if target.exists():require(target.read_bytes()==new_raw,'immutable_calendar_conflict')
        else:target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(new_raw)
        (root/'calendars/current.json').write_bytes(canonical({'schemaVersion':1,'sha256':revision,'path':path}))
    else:revision=current['revision']
    health['activeRevision']=revision
    from calendar_ops import coverage
    health['coverageWarnings']=coverage(snapshot if changed else current,now.date())
    if checked:hp.write_bytes(canonical(health))
    if checked and root==ROOT:
        from calendar_ops import record, status
        record(root,'check',revision,{'sourceChecks':len(results),'changedCalendars':changed},now=now)
        status(root,now=now)
    return {'activeRevision':revision,'checkedCalendars':checked,'changedCalendars':changed,
            'sourceChecks':len(results),'results':{k:health['calendars'][k]['status'] for k in checked}}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--force',action='store_true')
    parser.add_argument('--recovery',action='store_true',help='bounded coverage/source recovery for eligible calendars')
    args=parser.parse_args()
    result=sync(force=args.force,recovery=args.recovery)
    print(json.dumps(result,ensure_ascii=False,sort_keys=True))
    if __import__('os').environ.get('GITHUB_STEP_SUMMARY'):
        with open(__import__('os').environ['GITHUB_STEP_SUMMARY'],'a',encoding='utf-8') as stream:
            stream.write('### 交易日历检查\n\n版本：'+result['activeRevision']+'\n\n')
            for key,status in result['results'].items():stream.write('- '+key+'：'+status+'\n')
            stream.write('\n本次官方来源请求数：'+str(result['sourceChecks'])+'；日历变更数：'+str(len(result['changedCalendars']))+'。\n')


if __name__=='__main__':main()
