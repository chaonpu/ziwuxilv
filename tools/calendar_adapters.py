"""Scoped official annual adapters; no source readability implies full coverage."""
from datetime import date, timedelta
import re
from calendar_runtime import require
from calendar_sync import Page, MONTHS, LABELS, blank, parse_china

WEEKDAYS = 'Monday Tuesday Wednesday Thursday Friday Saturday Sunday'.split()
MONTH_PATTERN = '|'.join(MONTHS)


def checked_day(year, month, number, weekday=None):
    result = date(int(year), MONTHS[month], int(number))
    require(weekday is None or result.strftime('%A') == weekday, 'annual_weekday_mismatch')
    return result


def parse_hkex(text, hours):
    require('Half Day Trading' in Page(hours).plain() and '12:08' in hours and '12:10' in hours,
            'hkex_half_day_clock_evidence_missing')
    title = re.search(r'Hong Kong Securities Market Holiday Schedule for Year\s+(20\d{2})', text)
    require(title is not None and 'Securities Market is closed on Saturdays, Sundays' in text,
            'hkex_securities_annual_scope_missing')
    year = title[1]; record = blank(year, [])
    require('The following trading days are half-day trading day' in text, 'hkex_half_days_missing')
    closed, half = text[title.end():].split('The following trading days are half-day trading day', 1)
    pattern = r'(\d{1,2})\s+('+MONTH_PATTERN+r')\s+('+year+r')\s+('+'|'.join(WEEKDAYS)+r')\b'
    for m in re.finditer(pattern, closed):
        d = checked_day(m[3], m[2], m[1], m[4]).isoformat()
        require(d not in record['holidays'], 'hkex_duplicate_holiday')
        record['holidays'][d] = '港股休市'
    pattern = r'(\d{1,2})\s+('+MONTH_PATTERN+r')\s+('+year+r')\s*\(('+'|'.join(WEEKDAYS)+r')\)\s*-'
    for m in re.finditer(pattern, half):
        d = checked_day(m[3], m[2], m[1], m[4]).isoformat()
        require(d not in record['holidays'] and d not in record['overrides'], 'hkex_half_day_conflict')
        record['overrides'][d] = {'halfDay':True, 'closeMinute':730}
    require(10 <= len(record['holidays']) <= 20 and len(record['overrides']) == 3,
            'hkex_annual_incomplete')
    require(f'{year}-01-01' in record['holidays'] and any(d.startswith(year+'-12-') for d in record['holidays']),
            'hkex_annual_boundaries_missing')
    return {year:record}


def parse_b3(html):
    out = {}
    groups = list(re.finditer(r'<h2[^>]*>\s*Market Calendar (20\d{2})\s*</h2>(.*?)(?=<h2[^>]*>\s*Market Calendar|$)', html, re.S))
    latest = max((m[1] for m in groups), default='')
    for m in groups:
        year, block = m.groups(); record = blank(year, [])
        if year != latest:continue
        require(year not in out, 'b3_duplicate_annual_table')
        require('Holiday calendar for '+year in Page(block).plain(), 'b3_annual_scope_missing')
        blocks = re.split(r'<a\b[^>]*>\s*('+MONTH_PATTERN+r')\s*</a>', block)
        months = blocks[1::2]
        require(months == list(MONTHS), 'b3_twelve_months_missing')
        for i in range(1, len(blocks), 2):
            for row in Page(blocks[i+1]).rows:
                if not row or not row[0].isdigit():continue
                require(len(row) == 4, 'b3_row_shape_changed')
                d = date(int(year), MONTHS[blocks[i]], int(row[0])).isoformat()
                details = row[3]
                # Foreign clearing/bank holidays do not close Brazilian equities.
                if 'no trading on the equity' in details:
                    require('Listed B3' in details or 'BM&FBOVESPA Segment' in details, 'b3_equity_scope_changed')
                    require(d not in record['holidays'] and d not in record['overrides'], 'b3_duplicate_equity_holiday')
                    record['holidays'][d] = row[1][:100]
                elif 'Ash Wednesday' in row[1]:
                    require(d not in record['holidays'] and d not in record['overrides'], 'b3_conflicting_equity_event')
                    require('B3 Listed' in details or 'Listed B3' in details, 'b3_equity_scope_changed')
                    require('Trading and registration will start at 1:00 p.m.' in details,
                            'b3_special_open_time_changed')
                    record['overrides'][d] = {'openMinute':780}
                elif 'Listed B3' in details or 'B3 Listed' in details:
                    raise ValueError('b3_unrecognized_equity_event')
        require(10 <= len(record['holidays']) <= 18 and len(record['overrides']) == 1,
                'b3_annual_incomplete')
        require(f'{year}-01-01' in record['holidays'] and f'{year}-12-31' in record['holidays'],
                'b3_year_end_missing')
        out[year] = record
    require(bool(out), 'b3_annual_table_missing')
    return out



def parse_b3_circular(text, digest, notice=None):
    """Reviewed English circular 057/2026-VNC, Annex 1 A/B and Annex 2 §1.1."""
    if notice is None:
        require(digest=='183a8851f6a798e3e5ab94b9af048d72da9504fd586b3a8975abae28242928fd',
                'b3_circular_requires_review')
        ident,published,ash='057-2026-VNC',date(2026,11,17),date(2027,2,10)
    else:
        _,ident,published,ash=notice
    year=str(ash.year)
    issue=ident.replace('-','/',1)
    stamp=f'{published:%B} {published.day}, {published.year} {issue}'
    require(text.count(stamp)==1,'b3_circular_identity')
    annual, sep, special = text.partition('Annex 2 - Trading and post-trade hours for the Listed and OTC, Tesouro\n')
    require(bool(sep) and f'Annex 1 – Public holidays calendar for {year}' in annual,
            'b3_circular_annex_missing')
    require(annual.count(f'Table A - National public holidays and optional holidays in {year}')==1
            and annual.count(f'Table B – Public Holidays in São Paulo in {year}')==1
            and text.count('Annex 2 - Trading and post-trade hours for the Listed and OTC, Tesouro\n')==1,
            'b3_duplicate_annex')
    before, sep, table = annual.partition(f'Table A - National public holidays and optional holidays in {year}')
    require(bool(sep), 'b3_circular_table_a_missing')
    rows, sep, listed = table.partition('B3 Listed\nThere will be no:')
    require(bool(sep) and listed.lstrip().startswith('• Trading in the listed equity,'),
            'b3_circular_listed_scope')
    record = blank(year, [])
    month = None
    months = []
    for line in rows.splitlines():
        header = re.match(r'^('+MONTH_PATTERN+r')\b\s*', line)
        if header:
            month = header[1]
            months.append(month)
            line = line[header.end():]
        row = re.match(r'^(\d{1,2}) \((\w+)\)', line)
        require(row or not re.match(r'^\d+[ (]+\S',line),'b3_malformed_calendar_row')
        if row and month:
            weekday = 'Thursday' if row[2] == 'Thursdays' else row[2]
            day = checked_day(year, month, row[1], weekday).isoformat()
            require(day not in record['holidays'], 'b3_circular_duplicate_day')
            record['holidays'][day] = '休市'
    fixed='01-01 04-21 05-01 09-07 10-12 11-02 11-15 11-20 12-24 12-25 12-31'.split()
    expected=[date.fromisoformat(year+'-'+md) for md in fixed]
    expected.extend(ash+timedelta(days=n) for n in (-2,-1,44,106))
    require(months==list(MONTHS) and set(record['holidays'])=={d.isoformat() for d in expected if d.weekday()<5},
            'b3_circular_incomplete')
    local = listed.partition(f'Table B – Public Holidays in São Paulo in {year} (regular business day at B3)')[2]
    require(local.startswith('\nMonths Days Description\n'),'b3_circular_local_days')
    for month,day,label in ((1,25,'Anniversary of São Paulo City'),(7,9,'Constitutionalist Revolution Day')):
        d=date(ash.year,month,day)
        require(f'{d:%B} {day} ({d:%A}) {label}' in local and d.isoformat() not in record['holidays'],
                'b3_circular_local_days')
    require(special.count('1.1. B3 Listed\nExchange market (equities market assets)\n')==1,
            'b3_circular_cash_scope')
    scope = special.partition('1.1. B3 Listed\nExchange market (equities market assets)\n')[2].split('\f', 1)[0]
    scope = ' '.join(scope.split())
    require(f'markets on {ash:%B} {ash.day}, {year}' in special and
            scope.count('continuous trading session.')==1 and 'From 1:00 p.m. to 5:55 p.m. – continuous trading session.' in scope and
            scope.count('closing call for all cash market assets')==1 and 'From 5:55 p.m. to 6:00 p.m. – closing call for all cash market assets (round lots and odd lots).' in scope,
            'b3_circular_cash_hours')
    # Schema v1 can represent the full trading window, including the closing call.
    record['overrides'][ash.isoformat()] = {'openMinute':780, 'closeMinute':1080}
    return record


def parse_ice_brent(text, digest=None, pending=None):
    require('IFEU Trading Schedule: Oil, Utilities' in text and 'TRADING SCHEDULE KEY' in text,
            'ice_oil_product_schedule_missing')
    # -raw extraction preserves reading order; headers are removed, not dates.
    text = re.sub(r'(?m)^IFEU Trading Schedule:.*\n|^© .*\n', '', text.replace('\f','\n'))
    # A/B/C/D are product groups, not shared closing times. Apply an early
    # close only when the ICE key explicitly names Brent and its UK clock.
    key = text.split('TRADING SCHEDULE KEY', 1)[1]
    early_closes = {}
    for code in ('B', 'C'):
        section = re.search(r'(?ms)^' + code + r'[ \t]*$\n(.*?)(?=^[A-D][ \t]*$|\Z)', key)
        if section is None:continue
        trading = section[1].split('Settlement Times', 1)[0]
        closing = re.search(r'Early close at\s+(\d{1,2}):(\d{2}) UK', trading)
        brent = re.search(r'Brent,\s*WTI\s+and\s+Midland WTI AGC Futures & Options', trading)
        if closing is not None and brent is not None:
            hour, minute = map(int, closing.groups())
            require(0 < hour < 24 and 0 <= minute < 60, 'ice_brent_early_close_clock_invalid')
            early_closes[code] = {'closeMinute': hour * 60 + minute}
    sections = re.split(r'(?m)^(20\d{2}) Trading Schedule\s*$', text)
    out = {}
    for i in range(1, len(sections), 2):
        year, block = sections[i], sections[i+1].split('TRADING SCHEDULE KEY')[0]
        record = blank(year, []); seen = set()
        pattern = r'(?m)^('+'|'.join(WEEKDAYS)+r')\s+(\d{1,2})\s+('+MONTH_PATTERN+r')(?:\s+(20\d{2}))?\b'
        matches = list(re.finditer(pattern, block))
        for j, match in enumerate(matches):
            day_year = match[4] or year
            d = checked_day(day_year, match[3], match[2], match[1])
            if str(d.year) != year:continue
            body = block[match.end():matches[j+1].start() if j+1 < len(matches) else len(block)]
            # Status must precede product-specific additional closure text.
            status = re.search(r'(?<!\w)(Closed|TD|A|B|C\*?|D)(?!\w)', body)
            require(status is not None or 'Appendix' in body, 'ice_annual_status_unknown')
            value = 'Appendix' if 'Appendix' in body else status[1]
            label = d.isoformat(); seen.add(label)
            if value == 'Closed':record['holidays'][label] = 'ICE布伦特休市'
            elif value.rstrip('*') in early_closes and 'Appendix' not in body:
                record['overrides'][label] = early_closes[value.rstrip('*')]
            elif value not in ('A', 'TD') or 'Appendix' in body:
                record['unknownDates'].append(label)
        # Year-end appendices can contain additional exceptional days outside
        # the main table. Retain their exact printed dates as UNKNOWN.
        for number, month, explicit_year in re.findall(r'\b(\d{1,2})\s+(December)\s+(20\d{2})\b', text):
            if explicit_year == year:
                d = date(int(year), 12, int(number)).isoformat()
                if d not in record['holidays']:record['unknownDates'].append(d)
        record['unknownDates'] = sorted(set(record['unknownDates']) - set(record['holidays']))
        require(len(seen) >= 14 and f'{year}-01-01' in record['holidays']
                and any(d.startswith(year+'-03-') or d.startswith(year+'-04-') for d in record['holidays'])
                and any(d.startswith(year+'-12-') for d in seen), 'ice_annual_incomplete')
        out[year] = record
    require(bool(out), 'ice_annual_schedule_missing')
    appendices=re.split(r'(?m)^Appendix ([1-9])\nTrading Hours: Christmas and New Year Holidays\n',key)
    handled=set()
    require(len(set(appendices[1::2]))==len(appendices[1::2]),'ice_duplicate_appendix_number')
    for number,appendix in zip(appendices[1::2],appendices[2::2]):
        first=re.match(r'(?:'+'|'.join(WEEKDAYS)+r') \d{1,2} December (20\d{2})\s*\n',appendix)
        require(first and first[1] in out and first[1] not in handled,'ice_appendix_year_conflict')
        year=first[1]
        handled.add(year)
        try:
            apply_ice_appendix(out[year],appendix,year)
        except ValueError as exc:
            if pending is None:raise
            pending[year]=str(exc)
            del out[year]
    if pending is not None:
        for year in set(out)-handled:
            if any(d.startswith(year+'-12-') for d in out[year]['unknownDates']):
                pending[year]='ice_annual_appendix_requires_review'
    return out


def apply_ice_appendix(record, appendix, year):
    heading=r'(?m)^('+'|'.join(WEEKDAYS)+r') (\d{1,2}) (December|January) (20\d{2})[ \t]*$'
    headings=list(re.finditer(heading,appendix))
    blocks={}
    for i,m in enumerate(headings):
        day=checked_day(m[4],m[3],m[2],m[1])
        if m[3]=='January':
            require(day.year==int(year)+1,'ice_appendix_year_conflict')
            continue
        require(m[4]==year and day.isoformat() not in blocks,'ice_appendix_date_conflict')
        blocks[day.isoformat()]=appendix[m.end():headings[i+1].start() if i+1<len(headings) else len(appendix)].strip()
    expected={d for d in record['unknownDates']+list(record['holidays']) if d.startswith(year+'-12-')}
    require(set(blocks)==expected and 2<=len(blocks)<=7 and {year+'-12-24',year+'-12-31'}<=set(blocks),'ice_appendix_dates_incomplete')
    overrides={}
    exceptions=('UK Natural Gas and Power Contracts UK Natural Gas 1st Line Contracts '
                'UK Emissions Contracts IFEU Agricultural Commodity Contracts Precious Metal Contracts')
    for day,block in blocks.items():
        body=' '.join(block.split())
        if body=='The Exchange will be closed.':
            require(day in record['holidays'],'ice_appendix_closure_conflict')
            continue
        require(day not in record['holidays'],'ice_appendix_annual_conflict')
        if body.lower().startswith('the exchange will be open for trading'):
            prefix='The Exchange will be OPEN for trading (Regular hours and Settlement periods) except for the following contracts: '
            require(body.lower() in {(prefix+items).lower() for items in
                    (exceptions,exceptions.replace('IFEU Agricultural Commodity Contracts ',''))},
                    'ice_december_regular_scope')
            overrides[day]={}
            continue
        normalized=' '.join(block.split())
        require(normalized.startswith('Contract Time of designated settlement periods Trading ceases ')
                and len(re.findall(r'(?m)^Brent Futures and Options$',block))==1,'ice_trading_column_or_product_ambiguous')
        product=re.search(r'(?m)^Brent Futures and Options\n(?:Low Sulphur Gasoil Futures and Options\n)?'
                          r'WTI Futures and Options\nMidland WTI AGC Futures and Options\n'
                          r'Dubai Crude Futures and Options\nHeating Oil Futures and Options\n'
                          r'ULS Heating Oil Futures\nULS Diesel Futures\nRBOB Gasoline Futures and Options\n'
                          r'\d{2}:\d{2}-\d{2}:\d{2} \(GMT\)\n'
                          r'\d{2}:\d{2}-\d{2}:\d{2} \(ET\)\n'
                          r'(\d{2}):(\d{2}) \(GMT\)\n(\d{2}):(\d{2}) \(ET\)',block)
        require(product is not None,'ice_brent_trading_ceases_column_missing')
        hh,mm,et_hh,et_mm=map(int,product.groups())
        require(5<=hh<24 and 0<=mm<60 and (hh-5,mm)==(et_hh,et_mm),'ice_brent_clock_mismatch')
        overrides[day]={'closeMinute':hh*60+mm}
    record['overrides'].update(overrides)
    record['unknownDates']=[d for d in record['unknownDates'] if d not in overrides]


def parse_cme_affected_days(html):
    out = {}
    # Globex only: floor, clearing, BrokerTec and EBS are different calendars.
    groups = re.findall(r'<h[1-6]\b[^>]*>\s*(20\d{2}) CME Globex Trading Schedule\s*</h[1-6]>(.*?)(?=<h[1-6]\b|$)', html, re.S)
    for year, block in groups:
        require(year not in out,'cme_duplicate_annual_heading')
        rows = Page(block).rows
        header = ['U.S. HOLIDAY', 'INCLUDES THE FOLLOWING DATES:', 'HOLIDAY HOURS']
        require(header in rows, 'cme_globex_table_missing')
        rows = rows[rows.index(header)+1:]
        require(len(rows) == 11 and all(len(r) == 3 and r[2] == 'Holiday Schedule' for r in rows),
                'cme_globex_annual_incomplete')
        require('New Year' in rows[0][0] and 'New Year' in rows[-1][0]
                and all(any(label in r[0] for r in rows) for label in ('Thanksgiving', 'Christmas', 'Juneteenth', 'Labor')),
                'cme_globex_holiday_groups_missing')
        record = blank(year, [])
        previous_end=None
        for row in rows:
            value = row[1].replace('–', '-').replace('—', '-')
            cross = re.fullmatch(r'(\d{1,2}) ('+MONTH_PATTERN+r') (20\d{2})\s*-\s*(\d{1,2}) ('+MONTH_PATTERN+r') (20\d{2})', value)
            same = re.fullmatch(r'(\d{1,2})\s*-\s*(\d{1,2}) ('+MONTH_PATTERN+r') (20\d{2})', value)
            # 2027 Memorial Day crosses months without repeating the year.
            across = re.fullmatch(r'(\d{1,2}) ('+MONTH_PATTERN+r')\s*-\s*(\d{1,2}) ('+MONTH_PATTERN+r') (20\d{2})', value)
            eve = re.fullmatch(r'31 December ('+year+r') Markets Open', value)
            if eve and row is rows[-1] and re.fullmatch(r"New Year[’']s Eve",row[0]):
                # Open doesn't specify product times. Request product evidence.
                a = b = date(int(year),12,31)
            elif across:
                a = checked_day(across[5], across[2], across[1])
                b = checked_day(across[5], across[4], across[3])
                require(a.month+1==b.month,'cme_invalid_month_transition')
            elif cross:
                a = checked_day(cross[3], cross[2], cross[1]); b = checked_day(cross[6], cross[5], cross[4])
            elif same:
                a = checked_day(same[4], same[3], same[1]); b = checked_day(same[4], same[3], same[2])
            else:raise ValueError('cme_globex_date_range_changed')
            require(0 <= (b-a).days <= 7 and a.year<=int(year)<=b.year
                    and (previous_end is None or previous_end<a),'cme_globex_date_range_invalid')
            previous_end=b
            while a <= b:
                if str(a.year) == year:record['unknownDates'].append(a.isoformat())
                a += timedelta(days=1)
        record['unknownDates'] = sorted(set(record['unknownDates']))
        require(20 <= len(record['unknownDates']) <= 60, 'cme_affected_days_incomplete')
        out[year] = record
    require(bool(out), 'cme_globex_annual_scope_missing')
    return out


def notice_binding(spec, venue, url):
    matches = [(y, rows[venue]) for y, rows in spec.get('annualNotices', {}).items()
               if rows.get(venue, {}).get('url') == url]
    require(len(matches) <= 1, 'china_duplicate_notice_url')
    return matches[0] if matches else (None, None)


def china_notice_text(html):
    text = Page(html).plain()
    # PDF/HTML layout spans can split a year or a day. Only join within
    # Chinese date tokens. Keep the scope of this normalization local.
    text = re.sub(r'(?<!\d)2\s*0\s*\d\s*\d(?=\s*年)|\d\s+\d(?=\s*[月日])',
                  lambda m: re.sub(r'\s+', '', m[0]), text)
    text = re.sub(r'(?<=元)\s+(?=旦)|(?<=春)\s+(?=节)', '', text)
    text = re.sub(r'[(（]([一二三四五六七])[）)]\s*(?=(?:'+ '|'.join(LABELS)+r')\s*[:：])',
                  r'\1、', text)
    return text


def check_china_schedule(year, record, nights, venue):
    holidays = record['holidays']
    require(set(holidays.values()) == set(LABELS), 'china_seven_groups_required')
    expected = []
    previous = None
    for label in LABELS:
        dates = sorted(date.fromisoformat(d) for d, value in holidays.items() if value == label)
        first, last = dates[0], dates[-1]
        require(first.year == last.year == int(year) and (last-first).days+1 == len(dates)
                and (previous is None or first > previous), 'china_annual_group_order')
        previous = last
        eve = first - timedelta(days=1)
        while eve.weekday() >= 5:
            eve -= timedelta(days=1)
        expected.append(eve.isoformat())
    require(nights == ([] if venue == 'GFEX' else expected), 'china_night_alignment_invalid')


def parse_venue_notice(spec, venue, url, html):
    year, notice = notice_binding(spec, venue, url)
    if venue == 'CZCE' and url.startswith('https://english.czce.com.cn/'):
        return parse_china_futures_english(html)
    text = china_notice_text(html)
    compact = re.sub(r'\s+', '', text)
    if venue == 'SHFE':
        require(not re.search(r'上海国际能源交易中心(?:发布)?关于20\d{2}年休市安排', compact),
                'china_cross_posted_notice')
    if notice:
        issuer = {'SHFE':'上海期货交易所','INE':'上海国际能源交易中心','DCE':'大连商品交易所',
                  'CZCE':'郑州商品交易所','GFEX':'广州期货交易所'}[venue]
        require(issuer in compact and notice['number'] in compact
                and re.search(year+r'年(?:部分节假日|全年)?休市安排', compact),
                'china_annual_notice_identity_mismatch')
        ordinal = r'[一二三四五六七][、.](?=(?:'+'|'.join(LABELS)+r')[:：])'
        require([m[0][0] for m in re.finditer(ordinal,compact)]==list('一二三四五六七'),
                'china_annual_numbering_invalid')
        sections = re.split(ordinal,compact)[1:]
        require(len(sections)==7 and all(s.startswith(label) for label,s in zip(LABELS,sections)),
                'china_annual_section_order')
        for part in sections:
            dates = re.findall(r'(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日[（(](?:星期|周)(.)[）)]',part)
            require(len(dates)>=(2 if venue=='GFEX' else 3), 'china_annual_date_missing')
            for y, m, d, dow in dates:
                require(not y or y==year or (y==str(int(year)-1) and m=='12' and part.startswith('元旦')),
                        'china_annual_date_year_mismatch')
                require('一二三四五六日'[date(int(y or year),int(m),int(d)).weekday()]==dow,
                        'china_annual_weekday_mismatch')
    if notice and venue=='GFEX':
        require('不进行夜盘交易' not in compact,'china_unexpected_gfex_night_rule')
    data, nights = (parse_china(text), []) if venue == 'GFEX' else parse_china_futures(text)
    if notice:
        require(list(data)==[year], 'china_notice_year_mismatch')
        for label, part in zip(LABELS, sections):
            end = max(date.fromisoformat(d) for d,l in data[year]['holidays'].items() if l==label)
            resume = end + timedelta(days=1)
            while resume.weekday() >= 5:
                resume += timedelta(days=1)
            expected = f'{resume.month}月{resume.day}日'
            require(re.search(r'(?<!\d)'+expected+r'[（(](?:星期|周).[）)]起照常开市',part),
                    'china_annual_reopening_mismatch')
    return data, nights


def parse_china_futures(html):
    text = china_notice_text(html)
    # Reuse the checked seven-group range parser, with the futures annual title.
    title = re.search(r'(20\d{2})年(?:部分节假日|全年)?休市安排', text)
    require(title is not None, 'china_futures_annual_title_missing')
    year = title[1]
    candidates = parse_china(text)
    suspended = []
    for group in LABELS:
        part = re.search(re.escape(group)+r'\s*[:：](.*?)(?=(?:一|二|三|四|五|六|七|八)[、.]|$)', text[title.end():], re.S)
        require(part is not None, 'china_futures_group_missing')
        matches = re.findall(r'(?:(20\d{2})年)?(\d{1,2})月(\d{1,2})日[^。]*?(?:晚上|当晚)不进行夜盘交易', part[1])
        require(len(matches) == 1, 'china_futures_night_suspension_missing')
        yy, mm, dd = matches[0]
        suspension = date(int(yy or year), int(mm), int(dd)).isoformat()
        suspended.append(suspension)
    require(len(set(suspended)) == 7, 'china_futures_night_suspension_duplicate')
    return candidates, sorted(suspended)


def parse_china_futures_english(html):
    text=Page(html).plain().replace('’',"'")
    title=re.search(r'(?:Notice on )?Trading Schedule during National Holidays for Year\s+(20\d{2})',text,re.I)
    require(title is not None,'czce_english_annual_title_missing')
    year=int(title[1]);record=blank(str(year),[]);nights=[]
    names=("New Year's Day",'Spring Festival','Qingming Festival','Labor Day','Dragon Boat Festival','Mid-Autumn Festival','National Day')
    names_pattern='|'.join(re.escape(n) for n in names)
    parts=re.split(r'(?:\d+\s*[.)]\s*)?('+names_pattern+r')\s*:',text[title.end():],flags=re.I)
    found={parts[i].lower():parts[i+1] for i in range(1,len(parts),2)}
    require(set(found)=={n.lower() for n in names},'czce_seven_groups_missing')
    pattern=r'('+MONTH_PATTERN+r')\s+(\d{1,2}),?\s+(20\d{2})\s*\(('+'|'.join(WEEKDAYS)+r')\)'
    for name,label in zip(names,LABELS):
        part=found[name.lower()]
        period=re.search(r'The market will be closed (?:during holidays )?(?:from|on) (.*?)(?:and will be|The market will)',part,re.I|re.S)
        require(period is not None,'czce_closure_range_missing')
        values=re.findall(pattern,period[1]);require(len(values) in (1,2),'czce_closure_dates_invalid')
        first=checked_day(values[0][2],values[0][0],values[0][1],values[0][3]);last=checked_day(values[-1][2],values[-1][0],values[-1][1],values[-1][3])
        require(first.year==year and last.year==year and 0<=(last-first).days<=16,'czce_closure_range_invalid')
        while first<=last:
            record['holidays'][first.isoformat()]=label;first+=timedelta(days=1)
        night=re.search(r'There will be no night trading session on\s+'+pattern,part,re.I)
        require(night is not None,'czce_night_suspension_missing')
        nights.append(checked_day(night[3],night[1],night[2],night[4]).isoformat())
    require(15<=len(record['holidays'])<=55 and len(set(nights))==7,'czce_annual_incomplete')
    return {str(year):record},sorted(nights)


def reviewed_china_futures(root,spec,venue,url,now):
    """Year-bounded facts reviewed against official notice index text.

    This is an explicit reviewed fallback, never labelled as a live parse or
    given an invented digest for an unavailable source document.
    """
    import json,hashlib
    from calendar_runtime import canonical
    bound, notice = notice_binding(spec, venue, url)
    path = (spec.get('reviewedByYear', {}).get(bound, '') if bound
            else spec.get('reviewedFallback', ''))
    match=re.fullmatch(r'calendars/reviewed/([0-9a-f]{64})\.json',path)
    require(match is not None,'china_reviewed_fallback_not_configured')
    raw=(root/path).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==match[1],'china_reviewed_fallback_digest_mismatch')
    obj=json.loads(raw);year=str(obj.get('year',''))
    require(obj.get('schemaVersion')==1 and obj.get('calendarId')=='CN_FUTURES'
            and re.fullmatch('20[0-9]{2}',year) and obj.get('verificationMode')=='reviewed_official_index',
            'china_reviewed_fallback_scope_invalid')
    require(date.fromisoformat(obj['reviewedAt'])<=now.date()<=date.fromisoformat(obj['validThrough'])
            and obj['validThrough']==year+'-12-31' and int(year)>=now.year,'china_reviewed_fallback_expired')
    item=obj['venues'].get(venue,{})
    require(item.get('sourceUrl')==url and item.get('noticeYear')==int(year),'china_reviewed_venue_source_mismatch')
    if bound:
        require(year==bound and item.get('noticeNumber')==notice['number']
                and date.fromisoformat(item['noticePublishedAt'])<=date.fromisoformat(obj['reviewedAt']),
                'china_reviewed_notice_mismatch')
    ranges=item.get('holidayRanges',{})
    require(set(ranges)==set(LABELS),'china_reviewed_seven_groups_required')
    record=blank(year,[url])
    for label,(first,last) in ranges.items():
        first=date.fromisoformat(first);last=date.fromisoformat(last)
        require(first.year==int(year) and last.year==int(year) and 0<=(last-first).days<=16,'china_reviewed_range_invalid')
        while first<=last:
            require(first.isoformat() not in record['holidays'],'china_reviewed_holiday_overlap')
            record['holidays'][first.isoformat()]=label;first+=timedelta(days=1)
    night=item.get('nightSuspensionDates',[])
    require(len(night)==(0 if venue=='GFEX' else 7) and len(set(night))==len(night)
            and all(int(year)-1<=date.fromisoformat(d).year<=int(year) for d in night),'china_reviewed_night_dates_invalid')
    require(15<=len(record['holidays'])<=55,'china_reviewed_annual_incomplete')
    return {year:record},sorted(night),{'mode':'reviewed_official_index','reviewedAt':obj['reviewedAt'],
        'reviewManifestSha256':match[1],'sourceUrl':url}


def a50_unknown_provider_calendar(cal,html,first_unknown):
    """Withdraw unsupported future day claims; never infer a CFD session."""
    from copy import deepcopy
    require('富时中国A50' in html and 'CFD' in html
            and re.search(r'futures_app\.code\s*=\s*["\']CHA50CFD["\']',html), 'a50_provider_instrument_identity_missing')
    boundary=date.fromisoformat(first_unknown);result={};count=0
    for year,old in cal['years'].items():
        if int(year)<boundary.year:continue
        record=deepcopy(old);cursor=max(boundary,date(int(year),1,1));end=date(int(year),12,31)
        unknown=set(record['unknownDates'])
        while cursor<=end:
            label=cursor.isoformat();unknown.add(label)
            record['holidays'].pop(label,None);record['overrides'].pop(label,None)
            cursor+=timedelta(days=1);count+=1
        record['unknownDates']=sorted(unknown);result[year]=record
    require(0<count<=1100,'a50_uncertainty_range_invalid')
    return result


def parse_saudi(html, minimum_year=None):
    page = Page(html)
    require('Saudi Exchange Holiday Calendar' in page.plain(), 'saudi_exchange_scope_missing')
    out = {}; groups = {}
    for row in page.rows:
        if len(row) != 2:continue
        matches = re.findall(r'\b(\d{1,2})/(\d{1,2})/(20\d{2})\b', row[0])
        if not matches:continue
        title = row[1]
        if 'Founding Day' in title:label = '建国日'
        elif 'National Day' in title:label = '国庆日'
        elif 'Eid Al Adha' in title:label = '宰牲节'
        elif re.search(r'Eid Al Fit[e]?r', title):label = '开斋节'
        else:continue  # Listing announcements are not holidays.
        first = date(int(matches[0][2]), int(matches[0][1]), int(matches[0][0]))
        last = date(int(matches[-1][2]), int(matches[-1][1]), int(matches[-1][0]))
        if first.year < (minimum_year or date.today().year):continue
        require(first.year == last.year and 0 <= (last-first).days <= 14, 'saudi_holiday_range_invalid')
        year = str(first.year); record = out.setdefault(year, blank(year, [])); groups.setdefault(year, set()).add(label)
        if label in ('开斋节', '宰牲节'):
            # Listed range endpoints have varied historically. A dated final
            # trading/resumption statement is mandatory; estimates stay UNKNOWN.
            resume = re.search(r'Trading will resume after the holiday on\s*(\d{1,2})/(\d{1,2})/(20\d{2})', title)
            stopped = re.search(r'end of trading day\s*(\d{1,2})/(\d{1,2})/(20\d{2})', title)
            require(resume is not None and stopped is not None, 'saudi_final_trading_dates_missing')
            stop = date(int(stopped[3]), int(stopped[2]), int(stopped[1]))
            end = date(int(resume[3]), int(resume[2]), int(resume[1]))
            require(stop < first <= last < end and 0 < (end-stop).days <= 15, 'saudi_resumption_conflict')
            first, last = stop+timedelta(days=1), end-timedelta(days=1)
        while first <= last:
            if first.isoweekday() in (7,1,2,3,4):
                if 'UMM AL-QURA' in title:record['unknownDates'].append(first.isoformat())
                else:record['holidays'][first.isoformat()] = label
            first += timedelta(days=1)
    complete = {y:r for y,r in out.items() if groups[y] == {'建国日', '国庆日', '开斋节', '宰牲节'}}
    require(bool(complete), 'saudi_four_annual_holiday_groups_missing')
    return complete


def parse_bse(html):
    from bisect import bisect_right
    page=Page(html);text=''.join(page.text);offsets=[0]
    for chunk in page.text:offsets.append(offsets[-1]+len(chunk))
    headings=list(re.finditer(r'Trading\s+Holidays\s+for(?:\s+the)?(?:\s+Calendar\s+Year)?\s+(20\d{2})',text,re.I))
    scopes=[]
    for i,heading in enumerate(headings):
        label=text[heading.end():headings[i+1].start() if i+1<len(headings) else len(text)][:500]
        if re.match(r'\s*[-–—]?\s*Equity\s+Segment\s*,?\s*Equity\s+Derivatives?\s+Segment',label,re.I):
            scopes.append((heading.start(),heading[1],True))
        elif re.match(r'\s*[-–—]?\s*(?:for\s+(?:the\s+)?)?(?:Currency|Commodity|Debt|Electronic|SLB|RFQ|NDS)',label,re.I):
            scopes.append((heading.start(),heading[1],False))
    positions=[scope[0] for scope in scopes];rows_by_year={};notes_by_year={}
    for i,(start,year,equity) in enumerate(scopes):
        if equity:notes_by_year.setdefault(year,[]).append(text[start:scopes[i+1][0] if i+1<len(scopes) else len(text)])
    for row,index in zip(page.rows,page.row_text_indices):
        scope=bisect_right(positions,offsets[index])-1
        if scope>=0 and scopes[scope][2]:rows_by_year.setdefault(scopes[scope][1],[]).append(row)
    out={}
    for year,rows in rows_by_year.items():
        record = blank(year, []); ordinals = []; weekend_christmas=False
        for row in rows:
            if len(row) != 4 or not row[0].isdigit():continue
            found = re.fullmatch(r'(\d{1,2})-([A-Za-z]{3})-(?:20)?(\d{2})', row[2])
            require(found is not None and '20'+found[3] == year, 'bse_equity_row_date_invalid')
            months = {name[:3].lower():number for name, number in MONTHS.items()}
            day = date(int(year), months[found[2].lower()], int(found[1]))
            require(day.strftime('%A') == row[3], 'bse_equity_weekday_mismatch')
            if day.isoweekday()>5:
                if (day.month,day.day)==(12,25) and 'Christmas' in row[1]:
                    weekend_christmas=True
                continue
            require(day.isoformat() not in record['holidays'], 'bse_duplicate_holiday')
            ordinals.append(int(row[0])); record['holidays'][day.isoformat()] = row[1]
        require(ordinals == list(range(1, len(ordinals)+1)) and 13 <= len(ordinals) <= 22,
                'bse_equity_annual_incomplete')
        require(any('Republic' in v for v in record['holidays'].values())
                and (weekend_christmas or any('Christmas' in v for v in record['holidays'].values())), 'bse_annual_boundaries_missing')
        # A generic holiday table is insufficient evidence for special Sunday
        # opening times (Muhurat/Budget sessions). Keep known special dates UNKNOWN.
        for sentence in re.findall(r'Muhurat[^.\n]{0,250}',' '.join(' '.join(notes_by_year.get(year,[])).split()),re.I):
            values=[]
            for m in re.finditer(r'(\d{1,2})(?:st|nd|rd|th)?[ -]+('+MONTH_PATTERN+r')[ , -]+('+year+r')',sentence,re.I):
                values.append(date(int(year),MONTHS[m[2].title()],int(m[1])).isoformat())
            for m in re.finditer(r'('+MONTH_PATTERN+r')[ , -]+(\d{1,2})(?:st|nd|rd|th)?[ , -]+('+year+r')',sentence,re.I):
                values.append(date(int(year),MONTHS[m[1].title()],int(m[2])).isoformat())
            for special in values:
                record['holidays'].pop(special,None)
                record['unknownDates'].append(special)
        record['unknownDates']=sorted(set(record['unknownDates']))
        out[year] = record
    require(bool(out), 'bse_equity_annual_scope_missing')
    return out


def parse_bse_notice(payload):
    """Validate both numbered tables and the dated special-session footnote."""
    import json
    from datetime import datetime
    obj=json.loads(payload)
    require(obj.get('format')=='bse_equity_notice_v1','bse_notice_normalized_scope_invalid')
    year=obj['year']; text=obj['text']; tables=obj['tables']
    # Counts are verified against the original annual notice, not guessed
    # from the historic weekday-only count. Other years fail closed.
    require(year=='2027' and obj['noticeId']=='20261222-8','bse_notice_year_unreviewed')
    require(f'during the Calendar Year {year} for the Equity and Equity Derivatives Segments.' in text and
            'Following Holidays are Falling on Saturday / Sunday' in text,'bse_notice_annual_scope_missing')
    require(len(tables)==2,'bse_notice_two_tables_required')
    record=blank(year,[]); seen=set(); special=[]; weekend={}
    for table,count,is_weekend in zip(tables,(10,9),(False,True)):
        require(table[0]==['Sr.No.','Holidays','Date','Day'] and len(table)==count+1,
                'bse_notice_annual_incomplete')
        last=None
        for ordinal,row in enumerate(table[1:],1):
            require(len(row)==4 and row[0]==str(ordinal) and bool(row[1]),
                    'bse_notice_row_sequence_invalid')
            day=datetime.strptime(row[2],'%d-%b-%y').date()
            d=day.isoformat()
            require(str(day.year)==year and day.strftime('%A')==row[3] and
                    (day.isoweekday()>5)==is_weekend and d not in seen and (last is None or day>last),
                    'bse_notice_date_or_weekday_invalid')
            seen.add(d); last=day
            if row[1].endswith('*'):
                require(not is_weekend and 'Diwali' in row[1],'bse_notice_unknown_special_marker')
                special.append(day)
            elif is_weekend:weekend[d]=row[1]
            else:record['holidays'][d]=row[1]
    require(record['holidays'].get(year+'-01-26')=='Republic Day' and
            weekend.get(year+'-12-25')=='Christmas','bse_notice_annual_boundaries_missing')
    require(len(special)==1,'bse_notice_special_row_missing')
    note=re.findall(r'\*Muhurat Trading will be conducted on (\w+), (\w+ \d{1,2}, 20\d{2})\. Timings of Muhurat Trading shall be notified subsequently\.',text)
    require(len(note)==1,'bse_notice_muhurat_footnote_missing')
    weekday,stamp=note[0]; day=datetime.strptime(stamp,'%B %d, %Y').date()
    require(day==special[0] and day.strftime('%A')==weekday,'bse_notice_muhurat_date_mismatch')
    record['unknownDates']=[day.isoformat()]
    return {year:record}


def parse_bse_master(payload):
    import json
    from html import escape
    obj=json.loads(payload);weekend_row=None
    require(obj.get('format')=='bse_equity_master_tables_v1','bse_master_normalized_scope_invalid')
    text=' '.join(' '.join(obj['texts']).split());rows=[];years=set()
    for table in obj['tables']:
        for row in table:
            row=[v for v in row if v is not None and str(v).strip()]
            if len(row)!=4 or not str(row[0]).strip().isdigit():continue
            row=[' '.join(str(v or '').split()) for v in row]
            row[2]=re.sub(r',\s*',', ',row[2])
            day=None
            for pattern in ('%d-%b-%y','%d-%b-%Y','%B %d, %Y','%d %B, %Y','%d %B %Y','%B %d %Y'):
                try:
                    from datetime import datetime
                    day=datetime.strptime(row[2],pattern).date();break
                except ValueError:pass
            require(day is not None,'bse_master_row_date_invalid')
            require(day.strftime('%A')==row[3],'bse_equity_weekday_mismatch')
            if day.isoweekday()>5:
                if (day.month,day.day)==(12,25) and 'Christmas' in row[1]:
                    years.add(str(day.year))
                    weekend_row=['1',row[1],day.strftime('%d-%b-%y'),row[3]]
                continue
            years.add(str(day.year));rows.append([str(len(rows)+1),row[1],day.strftime('%d-%b-%y'),row[3]])
    require(len(years)==1,'bse_master_annual_year_ambiguous:'+','.join(sorted(years)));year=next(iter(years))
    require(year in text and 'Trading Holidays' in text,'bse_master_annual_heading_missing')
    if weekend_row:rows.append(weekend_row)
    html='Trading Holidays for '+year+' - Equity Segment, Equity Derivative Segment<table>'
    notes=' '.join(re.findall(r'Muhurat[^.\n]{0,250}',text,re.I))
    html+=''.join('<tr>'+''.join('<td>'+escape(v)+'</td>' for v in row)+'</tr>' for row in rows)+'</table><p>'+escape(notes)+'</p>'
    return parse_bse(html)


def parse_sgx(payload):
    import json, calendar
    obj=json.loads(payload);year=obj.get('year')
    require(obj.get('format')=='sgx_vector_calendar_v1' and obj.get('contract')=='NK'
            and isinstance(year,int) and 2020<=year<=2099, 'sgx_calendar_normalized_scope_invalid')
    require([m['month'] for m in obj['months']]==list(range(1,13)), 'sgx_twelve_months_missing')
    record=blank(str(year),[]);last=expiry=0
    for month in obj['months']:
        require(month['days']==calendar.monthrange(year,month['month'])[1], 'sgx_month_days_invalid')
        for event in month['events']:
            d=date(year,month['month'],event['day']).isoformat()
            require(event['kind'] in ('closed','lastTrading','expiry') and isinstance(event['allExcept'],bool)
                    and event['codes'] and all(re.fullmatch('[A-Z][A-Z0-9]*',c) for c in event['codes']), 'sgx_event_invalid')
            affected=('NK' not in event['codes']) if event['allExcept'] else ('NK' in event['codes'])
            if not affected:continue
            if event['kind']=='closed':record['holidays'][d]='SGX日经期货休市'
            elif event['kind']=='lastTrading':last+=1
            else:expiry+=1
    require(f'{year}-01-01' in record['holidays'] and len(record['holidays'])<=20
            and last==12 and expiry==12, 'sgx_nikkei_annual_incomplete')
    return {str(year):record}


def parse_krx(payload, year):
    import json
    obj = json.loads(payload)
    require(obj.get('year') == int(year) and obj.get('market') == 'KRX_CASH', 'krx_query_identity_mismatch')
    data = obj.get('response', {})
    require(isinstance(data, dict) and set(data) == {'block1'} and isinstance(data['block1'], list),
            'krx_annual_response_invalid')
    if not data['block1']:return {}
    record = blank(str(year), [])
    for row in data['block1']:
        require(isinstance(row, dict) and {'calnd_dd', 'calnd_dd_dy', 'kr_dy_tp', 'dy_tp_cd', 'holdy_eng_nm'} <= row.keys(),
                'krx_annual_fields_changed')
        day = date.fromisoformat(row['calnd_dd'])
        require(str(day.year) == str(year) and row['calnd_dd_dy'] == day.isoformat()
                and day.strftime('%A') == row['kr_dy_tp'] and day.strftime('%a').upper() == row['dy_tp_cd']
                and day.isoweekday() <= 5, 'krx_annual_date_invalid')
        require(day.isoformat() not in record['holidays'], 'krx_annual_duplicate_date')
        record['holidays'][day.isoformat()] = row['holdy_eng_nm'].strip() or '韩股休市'
    require(10 <= len(record['holidays']) <= 30
            and any(d.startswith(str(year)+'-12-') and label == 'End of Year Holiday'
                    for d,label in record['holidays'].items()), 'krx_annual_incomplete')
    first = date(int(year), 1, 1)
    require(first.isoweekday() > 5 or first.isoformat() in record['holidays'], 'krx_new_year_missing')
    return {str(year):record}


def guarded_source(adapter, texts):
    """Explicitly describe unsupported scope instead of claiming verification."""
    if adapter == 'blocked-a50-provider':
        raise ValueError('a50_cfd_provider_calendar_required_sgx_futures_not_equivalent')
    if adapter == 'blocked-sgx-product':
        require(any('Nikkei' in text or 'sgx' in text.lower() for text in texts), 'sgx_product_source_missing')
        raise ValueError('sgx_nikkei_product_closure_symbols_not_yet_machine_verified')
    raise ValueError('unknown_guarded_calendar_adapter')
