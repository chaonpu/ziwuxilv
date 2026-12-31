"""Bounded third-party CFD reference calendar, never a Sina provider guarantee.

The quote identity stays CHA50CFD. FOREX.com's own CFD specification and live
holiday table supply a clearly labelled reference window; no SGX substitution.
"""
from copy import deepcopy
from datetime import date, timedelta
import re
import unicodedata
from calendar_runtime import require


def normalize_sg_holiday_html(holiday_html, today):
    return normalize_regional_holiday_html(holiday_html,today,'SG')


def normalize_au_holiday_html(holiday_html,today):
    return normalize_regional_holiday_html(holiday_html,today,'AU')


def normalize_ca_holiday_html(holiday_html,today):
    return normalize_regional_holiday_html(holiday_html,today,'CA')


def normalize_uk_holiday_html(holiday_html,today):
    # UK rows have no unambiguous exchange-local clocks. Reject any
    # intraday exception instead of translating it as a Beijing time.
    return normalize_regional_holiday_html(holiday_html,today,'UK')


def normalize_regional_holiday_html(holiday_html, today, region):
    """Normalize a registered regional holiday table, not its different clock.

    The raw source hash and exact URL are preserved by the existing cache.
    Product, timezone, current-year footer and weekday/date agreement are
    required before converting the source's presentation to the CN schema.
    """
    from html import escape
    from calendar_sync import Page
    plain=Page(holiday_html).plain()
    lower=plain.lower()
    scope=(region=='SG' and 'market hours and holidays' in lower and 'upcoming holidays' in lower
           and 'all times listed are sgt' in lower) or (
           region=='AU' and 'forex.com trading hours' in lower and 'market holidays' in lower
           and re.search(r'\ball times listed below are (?:aest|aedt)\b',lower)) or (
           region=='UK' and 'market hours and holidays' in lower
           and 'trading hours on every market' in lower and 'gmt' in lower and 'bst' in lower) or (
           region=='CA' and 'market hours and holidays' in lower
           and 'all times listed below are et' in lower)
    require(scope and re.search(r'©\s*FOREX\.COM\s*'+str(today.year),plain,re.I),
            'a50_sg_reference_page_scope_or_year_invalid')
    months=('Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec')
    weekdays=('Mon','Tue','Wed','Thu','Fri','Sat','Sun')
    tables=[]
    for table in re.findall(r'<table\b[^>]*>.*?</table>',holiday_html,re.I|re.S):
        rows=Page(table).rows
        selected=[row for row in rows if row and row[0]=='China A50']
        if not selected:continue
        require(len(selected)==1 and rows and rows[0][0]=='Name',
                'a50_sg_reference_product_table_ambiguous')
        header=rows[0][1:];values=selected[0][1:]
        require(4<=len(header)<=40 and len(header)==len(values),'a50_sg_reference_table_incomplete')
        if region=='UK':
            require(all(v.lower() in ('normal hours','no trading') for v in values),
                    'a50_uk_intraday_clock_unverified')
        translated=['产品名称']
        for cell in header:
            found=re.fullmatch(r'(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)',cell)
            require(found is not None,'a50_sg_reference_date_format_changed')
            month=months.index(found[3])+1;day_number=int(found[2]);options=[]
            for year in (today.year-1,today.year,today.year+1):
                try:day=date(year,month,day_number)
                except ValueError:continue
                if -45<=(day-today).days<=62:options.append(day)
            require(len(options)==1 and weekdays[options[0].weekday()]==found[1],
                    'a50_sg_reference_weekday_or_year_mismatch')
            translated.append(f'{month}月{day_number}日')
        values=['中国A50指数']+[
            '照常' if value.strip().lower()=='normal hours' else
            '休市' if value.strip().lower()=='no trading' else '未核验特殊时段'
            for value in values]
        tables.append('<table>'+''.join('<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in row)+'</tr>'
                                       for row in (translated,values))+'</table>')
    require(bool(tables),'a50_sg_reference_product_table_missing')
    return ('交易时间和节假日安排 即将到来的节假日 北京时间(GMT+8) '
            +''.join(tables)+' © FOREX.COM '+str(today.year))


def save_reference_cache(root, identity, holiday_html, contracts, source_hashes, urls, now):
    """Persist only a successfully parsed live reference; cache hits never renew it."""
    import hashlib
    from html import escape
    from calendar_sync import Page
    from calendar_runtime import canonical
    reference_schedule(identity,holiday_html,contracts,now.date())
    tables=[]
    for table in re.findall(r'<table\b[^>]*>.*?</table>',holiday_html,re.I|re.S):
        rows=Page(table).rows
        selected=[row for row in rows if row and row[0]=='中国A50指数']
        if selected:
            tables.append('<table>'+''.join('<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in row)+'</tr>'
                                           for row in [rows[0]]+selected)+'</table>')
    body='交易时间和节假日安排 即将到来的节假日 北京时间(GMT+8) '+''.join(tables)+' © FOREX.COM '+str(now.year)
    obj={'schemaVersion':1,'checkedAt':now.isoformat(timespec='seconds'),'urls':urls,
         'sourceSha256':source_hashes,'holidayHtml':body}
    require(len(source_hashes)==3 and all(re.fullmatch('[0-9a-f]{64}',h) for h in source_hashes),'a50_cache_source_proof_missing')
    raw=canonical(obj);digest=hashlib.sha256(raw).hexdigest()
    directory=root/'calendars/a50-reference-cache';directory.mkdir(parents=True,exist_ok=True)
    path=directory/(digest+'.json')
    if path.exists():require(path.read_bytes()==raw,'a50_cache_immutable_conflict')
    else:path.write_bytes(raw)
    (directory/'current.json').write_bytes(canonical({'schemaVersion':1,'sha256':digest}))
    return digest


def load_reference_cache(root, identity, contracts, contract_hash, urls, now, *, alternate_urls=()):
    import hashlib,json
    from datetime import datetime
    directory=root/'calendars/a50-reference-cache'
    index=json.loads((directory/'current.json').read_bytes());digest=index.get('sha256','')
    require(index.get('schemaVersion')==1 and re.fullmatch('[0-9a-f]{64}',digest),'a50_cache_pointer_invalid')
    raw=(directory/(digest+'.json')).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==digest,'a50_cache_digest_mismatch')
    obj=json.loads(raw);stamp=datetime.fromisoformat(obj['checkedAt'])
    require(stamp.tzinfo is not None and 0<=(now-stamp).total_seconds()<=7*86400,'a50_cache_expired')
    require(obj.get('schemaVersion')==1 and obj.get('urls') in [urls,*alternate_urls]
            and len(obj.get('sourceSha256',[]))==3
            and all(re.fullmatch('[0-9a-f]{64}',h) for h in obj['sourceSha256'])
            and obj['sourceSha256'][2]==contract_hash,'a50_cache_source_scope_changed')
    reference=reference_schedule(identity,obj['holidayHtml'],contracts,stamp.date())
    reference['start']=(now.date()+timedelta(days=1)).isoformat()
    require(reference['start']<=reference['end'],'a50_cache_reference_window_expired')
    return reference,{'mode':'validated_reference_cache','sourceCheckedAt':obj['checkedAt'],
                      'sourceSha256':obj['sourceSha256'][1],'cacheSha256':digest,'maximumAgeDays':7,
                       'verifiedSourceUrls':obj['urls'],'holidaySourceUrl':obj['urls'][1]}


def reference_schedule(identity, holiday_html, contracts, today):
    from calendar_sync import Page
    require('富时中国A50' in identity and 'CFD' in identity
            and re.search(r'futures_app\.code\s*=\s*["\']CHA50CFD["\']',identity),
            'a50_sina_cfd_identity_missing')
    text=unicodedata.normalize('NFKC',contracts)
    rows=re.findall(r'(?:CHINAA50|CHINA\s+A50(?:\s+CFD\s+Micro|\s+Index))\s*\([^)]*A50[^)]*\)\s*([^\n]+)',text)
    pattern=r'09:00\s*-\s*16:30\s*&\s*17:00\s*-\s*05:15\s*周一至周五\s*\(新加坡\)'
    require(2<=len(rows)<=6 and all(re.match(pattern,row) for row in rows),'a50_cfd_weekly_specification_changed')
    plain=Page(holiday_html).plain()
    require('交易时间和节假日安排' in plain and '即将到来的节假日' in plain
            and re.search(r'北京时间\s*\(GMT\+8\)',unicodedata.normalize('NFKC',plain))
            and re.search(r'©\s*FOREX\.COM\s*'+str(today.year),plain,re.I),
            'a50_reference_page_scope_or_year_invalid')
    tables=[]
    for html in re.findall(r'<table\b[^>]*>.*?</table>',holiday_html,re.I|re.S):
        rows=Page(html).rows
        selected=[row for row in rows if row and row[0]=='中国A50指数']
        if not selected:continue
        require(len(selected)==1 and rows and rows[0][0]=='产品名称','a50_reference_product_table_ambiguous')
        header=rows[0][1:];values=selected[0][1:]
        require(4<=len(header)<=40 and len(header)==len(values),'a50_reference_table_incomplete')
        days=[]
        for cell in header:
            found=re.fullmatch(r'(\d{1,2})月(\d{1,2})日',cell)
            require(found is not None,'a50_reference_date_format_changed')
            options=[]
            for year in (today.year-1,today.year,today.year+1):
                try:day=date(year,int(found[1]),int(found[2]))
                except ValueError:continue
                if -45<=(day-today).days<=62:options.append(day)
            require(len(options)==1,'a50_reference_date_outside_rolling_window')
            days.append(options[0])
        require(days==sorted(set(days)) and 7<=(days[-1]-days[0]).days<=62
                and (days[0]-today).days<=31 and days[-1]>today,'a50_reference_stale_or_disordered_table')
        result={}
        for day,value in zip(days,values):
            if value in ('照常','正常交易','Normal trading hours'):kind='NORMAL'
            elif value in ('休市','闭市','Closed'):kind='CLOSED'
            else:kind='UNKNOWN' # Split/partial sessions need product clocks.
            result[day.isoformat()]=kind
        tables.append(result)
    require(tables and all(item==tables[0] for item in tables),'a50_reference_tables_missing_or_conflicting')
    end=min(date.fromisoformat(max(tables[0])),today+timedelta(days=45))
    return {'start':(today+timedelta(days=1)).isoformat(),'end':end.isoformat(),'exceptions':tables[0],
            'provider':'FOREX.com','evidenceLevel':'third_party_reference',
            'quoteInstrument':'SINA:CHA50CFD','referenceInstrument':'FOREX.com:CHINAA50 CFD',
            'providerScheduleVerified':False,'regularWeekdays':[1,2,3,4,5],
            'regularSessions':['09:00-16:30','17:00-05:15+1'],'timezone':'Asia/Shanghai',
            'dateResolution':'upcoming_month_day_relative_to_check','maximumHorizonDays':45}


def load_reviewed_reference(root, digest, identity, contracts, urls, alternate, now):
    """Bounded reviewed public holiday rows, never raw HTTP proof.

    Both registered regional holiday tables must agree. The evidence hash
    binds the recorded normalized facts, not an unavailable HTTP response.
    The current Sina identity and Chinese contract are still validated.
    """
    import hashlib,json
    from html import escape
    require(isinstance(digest,str) and re.fullmatch('[0-9a-f]{64}',digest),
            'a50_review_digest_invalid')
    raw=(root/'calendars/a50-reviewed'/(digest+'.json')).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==digest,'a50_review_digest_mismatch')
    obj=json.loads(raw);reviewed=date.fromisoformat(obj['reviewDate'])
    end=date.fromisoformat(obj['validThrough'])
    require(obj.get('schemaVersion')==1 and obj.get('calendarId')=='A50_CFD'
            and obj.get('evidenceKind')=='reviewed_public_page_rows_not_raw_http'
            and obj.get('provider')=='FOREX.com'
            and obj.get('quoteInstrument')=='SINA:CHA50CFD'
            and obj.get('referenceInstrument')=='FOREX.com:CHINAA50 CFD'
            and obj.get('timezone')=='Asia/Shanghai','a50_review_scope_invalid')
    require(0<=(now.date()-reviewed).days<=7 and now.date()<end
            and (end-reviewed).days<=45,'a50_review_expired')
    rows=obj['observations']
    # SG and AU also publish next-month columns ahead of the CN site.
    # Only categorical trading-day states are portable, never local clocks.
    registered=[[(urls[1],'GMT+8'),(alternate,'SGT')],
                [(alternate,'SGT'),('https://www.forex.com/en-au/help-and-support/market-trading-hours/','AEST')],
                [(alternate,'SGT'),('https://www.forex.com/en-au/help-and-support/market-trading-hours/','AEDT')]]
    require(isinstance(rows,list) and len(rows)==2 and alternate and
            [(row['url'],row['timezone']) for row in rows] in registered
            and all(row['product']=='China A50' for row in rows),
            'a50_review_source_scope_invalid')
    dates=rows[0]['dates'];states=rows[0]['states']
    require(dates==rows[1]['dates'] and states==rows[1]['states']
            and 4<=len(dates)<=40 and len(dates)==len(states)
            and all(value in ('NORMAL','CLOSED','UNKNOWN') for value in states),
            'a50_review_rows_conflict')
    parsed=[date.fromisoformat(value) for value in dates]
    require(parsed==sorted(set(parsed)) and parsed[-1]==end
            and reviewed<parsed[0]<=reviewed+timedelta(days=31),
            'a50_review_dates_invalid')
    if rows[0]['timezone']=='SGT':
        require(all(row.get('weekdayLabels')==[d.strftime('%a') for d in parsed] for row in rows),
                'a50_review_weekday_mismatch')
    labels={'NORMAL':'照常','CLOSED':'休市','UNKNOWN':'未核验特殊时段'}
    header=['产品名称']+[f'{day.month}月{day.day}日' for day in parsed]
    row=['中国A50指数']+[labels[value] for value in states]
    # Internal parser representation; never saved in the raw-source cache.
    body='交易时间和节假日安排 即将到来的节假日 北京时间(GMT+8) <table>'+''.join(
        '<tr>'+''.join('<td>'+escape(cell)+'</td>' for cell in cells)+'</tr>'
        for cells in (header,row))+'</table> © FOREX.COM '+str(reviewed.year)
    reference=reference_schedule(identity,body,contracts,reviewed)
    require(reference['end']==end.isoformat() and
            reference['exceptions']==dict(zip(dates,states)),'a50_review_window_mismatch')
    reference['start']=(now.date()+timedelta(days=1)).isoformat()
    reference.update(reviewMode='reviewed_public_page_rows',reviewDate=reviewed.isoformat(),
                     reviewEvidenceSha256=digest)
    proof={'mode':'reviewed_public_page_rows','reviewDate':reviewed.isoformat(),
           'evidenceSha256':digest,'validThrough':end.isoformat(),
           'maximumReuseDays':7,'verifiedSourceUrls':[urls[0],rows[0]['url'],rows[1]['url'],urls[2]]}
    return reference,proof


def apply_reference(calendar, schedule, today):
    """Only explicit daily reference overrides resolve future UNKNOWN entries."""
    from calendar_sync import blank
    start=date.fromisoformat(schedule['start']);end=date.fromisoformat(schedule['end'])
    require(today<start<=end and (end-today).days<=45,'a50_reference_application_window_invalid')
    years={str(y) for y in range(start.year,end.year+1)}
    years.update(y for y,r in calendar['years'].items() if r.get('reference',{}).get('evidenceLevel')=='third_party_reference' and int(y)>=today.year)
    result={}
    for year in sorted(years):
        record=deepcopy(calendar['years'].get(year) or blank(year,[]))
        unknown=set(record['unknownDates'])
        previous=record.get('reference',{})
        if previous.get('evidenceLevel')=='third_party_reference':
            cursor=max(today+timedelta(days=1),date.fromisoformat(previous['start']))
            last=date.fromisoformat(previous['end'])
            while cursor<=last:
                if str(cursor.year)==year:
                    day=cursor.isoformat();record['overrides'].pop(day,None);record['holidays'].pop(day,None);unknown.add(day)
                cursor+=timedelta(days=1)
        # Even a legacy seed can contain a calendar year with no bounded CFD
        # evidence. Never infer normal weekdays from that year's presence.
        cursor=max(today+timedelta(days=1),date(int(year),1,1))
        while cursor.year==int(year):
            key=cursor.isoformat()
            if not start<=cursor<=end and key not in record['overrides'] and key not in record['holidays']:
                unknown.add(key)
            cursor+=timedelta(days=1)
        # The broker can suspend its own CFD on a weekday while the same
        # underlying still has live Sina CHA50CFD quotes. Preserve the broker's
        # classification for audit, without confirming a Sina closure or open.
        closed_weekdays=[]
        cursor=start
        while cursor<=end:
            if str(cursor.year)==year:
                day=cursor.isoformat();kind=schedule['exceptions'].get(day,'NORMAL')
                record['overrides'].pop(day,None);record['holidays'].pop(day,None);unknown.discard(day)
                if kind=='CLOSED' and cursor.isoweekday()<=5:
                    closed_weekdays.append(day)
                    unknown.add(day)
                elif kind=='UNKNOWN':unknown.add(day)
                elif cursor.isoweekday()>5:record['holidays'][day]='周末（A50参考日历）'
                else:record['overrides'][day]={} # Explicit verified reference day.
            cursor+=timedelta(days=1)
        record['unknownDates']=sorted(unknown)
        record['reference']={k:v for k,v in schedule.items() if k!='exceptions'}
        if closed_weekdays:
            record['reference']['closedWeekdays']=closed_weekdays
        result[year]=record
    return result
