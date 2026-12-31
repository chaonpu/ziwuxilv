"""Bounded official-index lookups and dated product queries."""
from datetime import date, datetime, timedelta
from html import unescape
import re
import json
from urllib.parse import quote, unquote, urlencode, urlparse, parse_qs, urljoin

from calendar_runtime import require, CalendarUnavailable

B3_INDEX = ('https://www.b3.com.br/en_us/regulation/circular-letters-and-external-communications/'
            'circular-letters-and-external-communications/')
CME_PRODUCTS = 'https://www.cmegroup.com/services/trading-hours-by-product'


def b3_listing(year):
    return B3_INDEX+'?'+urlencode({'palavraChave':f'Public holidays calendar for {year}'})


def b3_pdf_url(url):
    return bool(re.fullmatch(r'https://www\.b3\.com\.br/data/files/(?:[A-F0-9]{2}/){4}'
                             r'[A-F0-9]{24}/CL%20\d{3}-20\d{2}-VNC%20[A-Za-z0-9_%.-]+(?:_EN|_ING)\.pdf',url)
                and re.fullmatch(r'[A-Za-z0-9 À-ÿ_.-]+',unquote(url.rsplit('/',1)[1])))


def b3_notices(html, year, today):
    from calendar_sync import Page
    require('filters.palavraChave.value' in html and ('accordion-navigation' in html or
            re.search(r'no (?:documents|results|records) (?:were )?found',html,re.I)),
            'b3_index_format_unrecognized')
    notices=[]
    for block in re.split(r'<li\s+class="accordion-navigation"[^>]*>',html)[1:]:
        block=block.split('</ul>',1)[0]
        title=re.search(r'<p class="secondary-text assunto-oficio">(.*?)</p>',block,re.S)
        if not title:continue
        subject=Page(title[1]).plain()
        if str(year) not in subject or not re.search(r'holiday.*calendar|calendar.*holiday',subject,re.I):continue
        special=re.fullmatch(r'Public holidays calendar for (\d{4}) and B3[’\x27]s working hours on '
                             r'([A-Za-z]+ \d{1,2}, \d{4}) \(Ash Wednesday\)',subject,re.I)
        require(special and 'revoked' not in Page(block).plain().lower(),'b3_index_title_requires_review')
        ash=datetime.strptime(special[2],'%B %d, %Y').date()
        ident=re.search(r'<p class="primary-text">(\d{3}-(20\d{2})-VNC)-Circular Letter</p>',block)
        when=re.search(r'<div class="least-content">(\d\d/\d\d/\d\d)</div>',block)
        require(ident and when,'b3_index_identity_missing')
        published=datetime.strptime(when[1],'%m/%d/%y').date()
        require(published.year==int(ident[2]) and year-1<=published.year<=year and published<=today
                and published<ash and ash.year==year and ash.weekday()==2 and ash.month in (2,3),
                'b3_index_dates_invalid')
        links=re.findall(r'<a title="'+ident[1]+r'" href="([^"]+)">Download Document</a>',block)
        require(len(links)==1 and links[0].startswith('/data/files/'),'b3_index_document_conflict')
        url='https://www.b3.com.br'+quote(unquote(unescape(links[0])),safe='/')
        require(b3_pdf_url(url) and '/CL%20'+ident[1]+'%20' in url,'b3_document_origin_invalid')
        notices.append((url,ident[1],published,ash))
    require(len(notices)<=1,'b3_index_same_year_conflict')
    return notices


def cme_query(start,end):
    return CME_PRODUCTS+'?'+urlencode(dict(id='133,146,318,437,458,425',pageNumber=1,pageSize=7,
        cleared='Futures',sortAsc='true',fromEventDate=start.isoformat(),toEventDate=end.isoformat()),safe=',')


def cme_queries(candidates,today):
    affected=sorted({date.fromisoformat(day) for record in candidates.values() for day in record['unknownDates']
                     if today<date.fromisoformat(day)<=today+timedelta(days=45)})
    runs=[]
    for day in affected:
        if runs and day==runs[-1][-1]+timedelta(days=1):runs[-1].append(day)
        else:runs.append([day])
    require(len(runs)<=8,'cme_too_many_holiday_windows')
    return [(cme_query(days[0]-timedelta(days=3),days[-1]+timedelta(days=3)),days) for days in runs]



SSE_SEARCH = 'https://query.sse.com.cn/search/getESSearchDoc.do'
SZSE_GENERAL = 'https://www.szse.cn/disclosure/notice/general/index.html'
SSE_DOC = r'https://www\.sse\.com\.cn/disclosure/(?:announcement/general|dealinstruc/closed)/c/c_(20\d{6})_(\d+)\.shtml'
SZSE_DOC = r'https://www\.szse\.cn/disclosure/notice/general/t(20\d{6})_(\d+)\.html'


def sse_annual_query(year, start, end):
    require(0 <= (end-start).days <= 90 and year-1 <= start.year <= end.year <= year,
            'sse_query_date_scope')
    return SSE_SEARCH+'?'+urlencode(dict(keyword=f'{year}年部分节假日休市安排',
        page=0, limit=10, spaceId=3, siteName='sse', keywordPosition='title',
        publishTimeStart=start.isoformat()+' 00:00:00',
        publishTimeEnd=end.isoformat()+' 23:59:59',
        channelId=10001, channelCode='8319,9725', jsonCallBack='cb'))


def sse_annual_query_allowed(url):
    if not url.startswith(SSE_SEARCH+'?'):return False
    try:
        q=parse_qs(urlparse(url).query)
        year=int(re.fullmatch(r'(20\d{2})年部分节假日休市安排',q['keyword'][0])[1])
        start,end=(date.fromisoformat(q[k][0][:10]) for k in ('publishTimeStart','publishTimeEnd'))
        return url==sse_annual_query(year,start,end)
    except (ValueError, KeyError, TypeError):return False


def annual_title(title, year, venue):
    prefix='上海证券交易所' if venue=='SSE' else '深圳证券交易所'
    return bool(re.fullmatch(r'(?:关于)?(?:'+prefix+r')?'+str(year)+
        r'\s*年\s*(?:部分节假日|全年)?\s*休市安排(?:的通知|的公告)?',title.strip()))


def sse_annual_notices(payload, url):
    """Read only the official search response, then fetch the original notices."""
    q=parse_qs(urlparse(url).query)
    require(sse_annual_query_allowed(url),'sse_query_origin_invalid')
    year=int(q['keyword'][0][:4])
    start,end=(date.fromisoformat(q[k][0][:10]) for k in ('publishTimeStart','publishTimeEnd'))
    match=re.fullmatch(r'\s*cb\((\{.*\})\)\s*;?\s*',payload,re.S)
    require(match,'sse_search_wrapper_invalid')
    obj=json.loads(match[1])
    require(obj.get('code')=='0' and obj.get('channelCode')=='8319,9725','sse_search_response_invalid')
    data=obj.get('data',{})
    rows=data.get('knowledgeList')
    require(isinstance(rows,list) and data.get('originKeyword')==q['keyword'][0]
        and data.get('page')==0 and data.get('limit')==10
        and data.get('totalSize')==len(rows)<=10 and data.get('totalPage') in (0,1),
        'sse_search_incomplete')
    found=[]
    for row in rows:
        require(isinstance(row,dict) and isinstance(row.get('title'),str),'sse_search_row_invalid')
        title=unescape(re.sub(r'</?em>','',row['title'],flags=re.I))
        if not annual_title(title,year,'SSE'):continue
        fields=row.get('extend',[])
        require(isinstance(fields,list),'sse_search_row_invalid')
        def field(name):
            values=[e.get('value') for e in fields if isinstance(e,dict) and e.get('name')==name]
            require(len(values)==1 and isinstance(values[0],str),'sse_search_document_identity')
            return values[0]
        path=field('CURL')
        # The official CMS emits a duplicate slash between announcement/general.
        require(path.startswith('/disclosure/'),'sse_search_document_origin')
        path=re.sub(r'/+','/',path)
        document='https://www.sse.com.cn'+path
        m=re.fullmatch(SSE_DOC,document)
        require(m and field('CCHANNELCODE') in ('8319','9725') and
                row.get('documentId')=='CMS'+m[2]+'_28_'+field('CCHANNELCODE'),
                'sse_search_document_identity')
        published=datetime.strptime(m[1],'%Y%m%d').date()
        require(start<=published<=end and str(row.get('createTime',''))[:10]==published.isoformat(),
                'sse_search_document_date')
        found.append(document)
    return sorted(set(found))


def szse_script_notices(html, listing, today):
    """Read literal paired variables on the official listing; never run JS."""
    require(listing==SZSE_GENERAL,'szse_listing_origin_invalid')
    found=[]
    for block in re.findall(r'<script\b[^>]*>(.*?)</script\s*>',html,re.I|re.S):
        hrefs=re.findall(r'^\s*var\s+curHref\s*=\s*([\x27"])([^\x27"\r\n]+)\1\s*;',block,re.M)
        titles=re.findall(r'^\s*var\s+curTitle\s*=\s*([\x27"])([^\x27"\r\n]+)\1\s*;',block,re.M)
        if len(hrefs)!=1 or len(titles)!=1:continue
        if not any(annual_title(titles[0][1],y,'SZSE') for y in (today.year,today.year+1)):continue
        href=hrefs[0][1]
        if not re.fullmatch(r'\./t20\d{6}_\d+\.html',href):continue
        url=urljoin(listing,href)
        m=re.fullmatch(SZSE_DOC,url)
        if m and date(today.year-1,1,1)<=datetime.strptime(m[1],'%Y%m%d').date()<=today:
            found.append(url)
    result=sorted(set(found))
    require(len(result)<=12,'szse_script_discovery_limit')
    return result

def discovery_url_allowed(url):
    if b3_pdf_url(url) or sse_annual_query_allowed(url):return True
    parsed=urlparse(url)
    if url.startswith(B3_INDEX+'?'):
        match=re.search(r'20\d\d$',url)
        return bool(match and url==b3_listing(int(match[0])))
    if not url.startswith(CME_PRODUCTS+'?'):return False
    match=re.search(r'&fromEventDate=(20\d\d-\d\d-\d\d)&toEventDate=(20\d\d-\d\d-\d\d)$',parsed.query)
    if not match:return False
    start,end=map(date.fromisoformat,match.groups())
    return 1<=(end-start).days<=12 and url==cme_query(start,end)


def cme_product_windows(payload, days, url):
    """Confirm complete per-symbol timelines bounded by observed matching transitions."""
    import json
    from zoneinfo import ZoneInfo
    from urllib.parse import parse_qs
    query=parse_qs(urlparse(url).query)
    start,end=(date.fromisoformat(query[k][0]) for k in ('fromEventDate','toEventDate'))
    require(discovery_url_allowed(url) and all(start<d<end for d in days),'cme_product_query_scope')
    obj=json.loads(payload)
    props=obj['props']
    require(props.get('hasEvents') is True and props.get('total')==6 and props.get('pageTotal')==1
            and props.get('pageNumber')==1 and len(obj['products'])==6,'cme_incomplete_product_page')
    ids={'YM':318,'NQ':146,'ES':133,'GC':437,'SI':458,'CL':425}
    result={};seen=set();group_events={}
    expected=[(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]
    ct,ny=ZoneInfo('America/Chicago'),ZoneInfo('America/New_York')
    for p in obj['products']:
        symbol=p['globex']
        require(symbol in ids and symbol not in seen and p['id']==ids[symbol] and p['foi']=='Futures'
                and p['prodGroup']==symbol,'cme_product_identity_conflict')
        seen.add(symbol)
        group='EQUITY_INDEX' if symbol in ('YM','NQ','ES') else 'METALS_ENERGY'
        rows=p['tradingHours']['schedules']
        require([r['eventDate'] for r in rows]==expected and all(r['groupCode']==symbol for r in rows),
                'cme_daily_rows_incomplete')
        events=[];active=None
        for row in rows:
            civil=date.fromisoformat(row['eventDate'])
            require(isinstance(row['events'],list),'cme_invalid_events')
            for event in row['events']:
                state=event['marketEventType'];trade=date.fromisoformat(event['tradingDate'])
                clock=event['eventTime']
                require(state in ('open','closed','preopen','paused','pcp') and
                        re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',clock)
                        and civil<=trade<=civil+timedelta(days=4),'cme_event_invalid')
                instant=datetime.fromisoformat(civil.isoformat()+'T'+clock).replace(tzinfo=ct).astimezone(ny)
                require(not events or instant>events[-1][0],'cme_events_unordered')
                if state=='open':
                    require(active is None and (not events or events[-1][1] not in ('preopen','paused')
                            or events[-1][2]==trade),'cme_open_trade_date_conflict')
                    require((trade>civil)==(instant.hour>=17),'cme_overnight_open_conflict')
                    active=trade
                elif state=='closed':
                    require(not events or active==trade or events[-1][1] in ('paused','pcp')
                            and events[-1][2]==trade,'cme_close_trade_date_conflict')
                    active=None
                elif state in ('paused','pcp'):
                    require(active==trade or not events,'cme_pause_trade_date_conflict')
                    active=None
                elif active is not None:
                    # Keep the rejection, but capture the validated transition
                    # rather than treating the entire request as a network error.
                    err=CalendarUnavailable('cme_preopen_during_trading')
                    err.transition={'symbol':symbol,'group':group,'previousState':events[-1][1],
                                    'previousAtNY':events[-1][0].isoformat(),'activeTradeDate':active.isoformat(),
                                    'nextState':state,'eventAtNY':instant.isoformat(),
                                    'eventAtCT':instant.astimezone(ct).isoformat(),'tradeDate':trade.isoformat()}
                    raise err
                events.append((instant,state,trade))
        require(any(e[1]=='open' for e in events) and any(e[1]=='closed' for e in events),'cme_no_trading_transitions')
        require(group_events.setdefault(group,events)==events,'cme_group_trade_date_or_state_conflict')
        for day in days:
            windows=[]
            for (left,state,_),(right,next_state,_) in zip(events,events[1:]):
                if right.date()<day or left.date()>day:continue
                a=left.hour*60+left.minute if left.date()==day else 0
                b=right.hour*60+right.minute if right.date()==day else 1440
                if a>=b:continue
                tone='OPEN' if state=='open' else 'WAITING' if (state!='closed' or
                        left.date()==right.date() and next_state in ('preopen','open')) else 'CLOSED'
                if windows and windows[-1]['tone']==tone:windows[-1]['endMinute']=b
                else:windows.append({'startMinute':a,'endMinute':b,'tone':tone})
            require(windows and windows[0]['startMinute']==0 and windows[-1]['endMinute']==1440,
                    'cme_missing_boundary_event')
            groups=result.setdefault(day.isoformat(),{})
            require(groups.get(group,windows)==windows,'cme_product_group_disagrees')
            groups[group]=windows
    return result
