"""Validate annual notices and separately published closing times."""
from copy import deepcopy
from datetime import date
import hashlib
import json
import re
from urllib.parse import urlparse
from calendar_runtime import require


PARIS_2026_XLSX = 'https://www.euronext.com/media/16687/download'
PARIS_2026_SHA256 = '7a30e02d54915a79bd9192c60d4bde7beda92a8bdde7c95562d7434491377b2a'


def paris_reviewed_workbook(raw):
    """Accept only the reviewed exchange workbook, never a generic download page.

    Appendix to 4-01 Manual OPTQ, J9 dates and C324:L325, Paris CAC40
    F1/F2: 09:00–13:55 continuous, 14:00 closing auction, then trade-at-last
    until 14:05 CET. The auction fixes the cash close. A revised file needs
    a fresh review, and these clocks do not apply to any other year.
    """
    require(hashlib.sha256(raw).hexdigest() == PARIS_2026_SHA256,
            'paris_cac40_workbook_not_reviewed')
    return {'2026-12-24': 840, '2026-12-31': 840}


def mainland_pair(urls, records, today, state):
    """Match a year independently on SSE and SZSE, never join different years."""
    from calendar_sync import parse_china, parse_china_english
    years = {}
    state['annualSources'] = []
    for url, reply in zip(urls, records):
        if reply['status'] != 'ok':
            continue
        host = urlparse(url).hostname
        venue = {'www.sse.com.cn':'SSE', 'www.szse.cn':'SZSE', 'investor.szse.cn':'SZSE'}.get(host)
        require(venue, 'china_unknown_venue')
        try:
            parse = parse_china_english if host == 'investor.szse.cn' else parse_china
            data = parse(reply['text'])
        except ValueError as exc:
            state['annualSources'].append({'url':url,'reason':str(exc)[:120]})
            continue
        for year, row in data.items():
            if int(year) not in (today.year, today.year+1):
                continue
            state['annualSources'].append({'url':url,'year':year,'venue':venue})
            years.setdefault(year, {}).setdefault(venue, []).append((url,row))
    result = {}
    state['verifiedSourceUrlsByYear'] = {}
    for year, pair in years.items():
        if set(pair) != {'SSE','SZSE'}:
            state.setdefault('awaitingVenueByYear',{})[year] = sorted({'SSE','SZSE'}-set(pair))
            continue
        sources = pair['SSE'] + pair['SZSE']
        weekdays = {frozenset(d for d in r['holidays'] if date.fromisoformat(d).weekday()<5)
                    for _,r in sources}
        if len(weekdays) != 1:
            state.setdefault('failedSourceYears',{})[year]='china_official_sources_conflict'
            continue
        result[year] = sources[0][1]
        state['verifiedSourceUrlsByYear'][year] = [u for u,_ in sources]
    require(result,'china_official_sources_conflict' if state.get('failedSourceYears') else 'china_matching_annual_sources_missing')
    return result


def xetra_final(text, year):
    """XETR cash trading endpoint, not a claim about the last index print."""
    text=' '.join(text.replace('®','').split())
    m=re.search(r'Final trading session on (\d{1,2}) December ('+year+r')\b',text)
    require(m and 'Central European Time (CET)' in text and 'MIC: XETR' in text,
            'xetra_final_session_scope_missing')
    d=date(int(year),12,int(m[1]))
    require(d.strftime('%A, %d December %Y') in text,'xetra_final_session_weekday')
    section=text.split('MIC: XETR',1)[1].split('Availability of off-book',1)[0]
    require('2.00 p.m. Closing auction call' in section
            and 'no earlier than 2.05 p.m.' in section and
            re.search(r'For DAX, MDAX and SDAX instruments, the subsequent Trade-at-Close period will end at 2\.10 p\.m\.',section),
            'xetra_dax_clock_unverified')
    return {d.isoformat():850}


def paris_half_days(text, year):
    """Only accept explicit Paris cash-equity end times for both days."""
    text=' '.join(text.split())
    require(re.search(r'(?:24 (?:and|&) 31 December '+year+r'|24 December '+year+r' and 31 December '+year+r')',text)
            and 'CET' in text and 'Euronext' in text,'paris_appendix_scope_missing')
    matches=re.findall(r'(?:Euronext )?Paris (?:cash )?(?:Equities|Equity instruments) (?:will close at|close at|closing time) (1[0-6]):([0-5]\d) CET\b',text,re.I)
    require(len(set(matches))==1,'paris_equity_close_ambiguous')
    hour,minute=map(int,matches[0])
    return {year+'-12-'+d:hour*60+minute for d in ('24','31')}


def apply_europe(key, candidates, existing, spec, today, inspect, state):
    year=str(today.year)
    base=candidates.get(year) or existing.get(year)
    if not base:
        return
    # A rolling annual page can have dropped the current year by December.
    # Add the exchange's dated notice only to that same verified annual base.
    urls=spec.get('closingNotices',{}).get(year,[])
    if key=='FR_EQ':
        urls=urls+[u for u in spec['urls'][1:] if year in u]
    if not urls:
        return
    parsed=[]
    for url in urls:
        record=inspect(url)
        if record['status']!='ok':
            state.setdefault('closingNoticeFailures',{})[url]='source_unavailable'
            continue
        try:
            if url == PARIS_2026_XLSX:
                require(key == 'FR_EQ' and year == '2026' and record.get('sha256') == PARIS_2026_SHA256,
                        'paris_cac40_workbook_scope_mismatch')
                clocks=json.loads(record['text'])
            else:
                clocks=(xetra_final if key=='DE_EQ' else paris_half_days)(record['text'],year)
        except ValueError as exc:
            state.setdefault('closingNoticeFailures',{})[url]=str(exc)
            continue
        parsed.append((url,clocks))
    if not parsed:
        return
    result=deepcopy(base)
    clocks=parsed[0][1]
    require(all(c==clocks for _,c in parsed),'closing_notices_conflict')
    for day,end in clocks.items():
        if day<=today.isoformat():
            continue
        rule={'halfDay':True,'closeMinute':end}
        previous=existing.get(year,{}).get('overrides',{}).get(day)
        require(day not in result['holidays'] and previous in (None,rule)
                and (day in result['unknownDates'] or previous==rule),'closing_notice_calendar_conflict')
        if day in result['unknownDates']:
            result['unknownDates'].remove(day)
        result['overrides'][day]=rule
    candidates[year]=result
    state['verifiedSourceUrlsByYear']={y:[spec['urls'][0]] for y in candidates}
    state['verifiedSourceUrlsByYear'][year]=list(dict.fromkeys(base.get('sources',[])+[spec['urls'][0]]+[u for u,_ in parsed]))
    state['closingNoticeMinutes']=clocks
