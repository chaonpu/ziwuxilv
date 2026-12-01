"""Short-lived, source-bound TWSE language evidence; never use two cached sides."""
import hashlib
import json
import re
from datetime import datetime
from calendar_runtime import canonical, require


def pointer(root,url):
    return root/'calendars/twse-source-cache'/('url-'+hashlib.sha256(url.encode()).hexdigest()+'.json')


def save(root,url,year,english,body,source_hash,now,parse):
    require(set(parse(body,english=english))=={year},'twse_cache_year_scope_invalid')
    require(re.fullmatch('[0-9a-f]{64}',source_hash) is not None,'twse_cache_source_proof_missing')
    obj={'schemaVersion':1,'sourceUrl':url,'year':year,'english':english,
         'checkedAt':now.isoformat(timespec='seconds'),'sourceSha256':source_hash,'body':body}
    raw=canonical(obj);digest=hashlib.sha256(raw).hexdigest()
    index=pointer(root,url);index.parent.mkdir(parents=True,exist_ok=True)
    path=index.parent/(digest+'.json')
    if path.exists():require(path.read_bytes()==raw,'twse_cache_immutable_conflict')
    else:path.write_bytes(raw)
    index.write_bytes(canonical({'schemaVersion':1,'sha256':digest}))


def load(root,url,year,english,now,parse):
    index_path=pointer(root,url)
    index=json.loads(index_path.read_bytes());digest=index.get('sha256','')
    require(index.get('schemaVersion')==1 and re.fullmatch('[0-9a-f]{64}',digest) is not None,
            'twse_cache_pointer_invalid')
    raw=(index_path.parent/(digest+'.json')).read_bytes()
    require(hashlib.sha256(raw).hexdigest()==digest,'twse_cache_digest_invalid')
    obj=json.loads(raw)
    require(obj.get('schemaVersion')==1 and obj.get('sourceUrl')==url and obj.get('year')==year
            and obj.get('english') is english and re.fullmatch('[0-9a-f]{64}',obj.get('sourceSha256','')) is not None,
            'twse_cache_scope_invalid')
    stamp=datetime.fromisoformat(obj['checkedAt'])
    require(stamp.tzinfo is not None and 0<=(now-stamp).total_seconds()<=72*3600,'twse_cache_expired')
    parsed=parse(obj['body'],english=english)
    require(set(parsed)=={year},'twse_cache_year_scope_invalid')
    return parsed,{'sourceUrl':url,'sourceSha256':obj['sourceSha256'],'sourceCheckedAt':obj['checkedAt'],
                   'cacheSha256':digest,'maximumAgeHours':72}


def pair(root,urls,records,year,now,parse):
    """Cache each valid live side even if the other language fails this run."""
    parsed=[None,None];errors=[];proofs=[]
    for j,(record,url) in enumerate(zip(records,urls)):
        if record['status']!='ok':continue
        try:
            value=parse(record['text'],english=bool(j))
            require(not value or set(value)=={year},'twse_official_year_conflict')
            if value:save(root,url,year,bool(j),record['text'],record['sha256'],now,parse)
            else:pointer(root,url).unlink(missing_ok=True)
            parsed[j]=value
        except (ValueError,KeyError,TypeError,OSError) as exc:
            pointer(root,url).unlink(missing_ok=True)
            errors.append(str(exc)[:150])
    require(not errors,errors[0] if errors else 'twse_live_source_invalid')
    require(any(record['status']=='ok' for record in records),'twse_both_languages_unavailable')
    for j,(record,url) in enumerate(zip(records,urls)):
        if record['status']=='ok':continue
        try:
            parsed[j],proof=load(root,url,year,bool(j),now,parse)
            proofs.append(proof)
        except (ValueError,KeyError,TypeError,OSError):
            raise ValueError('twse_year_transport_unavailable') from None
    first,second=parsed
    require(first.keys()==second.keys(),'twse_official_year_conflict')
    if not first:return {},[]
    require(set(first)=={year} and set(first[year]['holidays'])==set(second[year]['holidays']),
            'twse_official_sources_conflict')
    return first,proofs
