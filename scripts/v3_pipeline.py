"""Local ApplyPilot helpers. No application POST, login, or submission capability."""
import argparse, csv, hashlib, html, json, os, re, sqlite3, tempfile
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode
from urllib.request import Request, urlopen
from employer_authorization import legacy_sponsorship_exclusion, stem_opt_block

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / 'private'

def atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as f: f.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def save(path, data): atomic(path, json.dumps(data, ensure_ascii=False, indent=2))
def load(path): return json.loads(Path(path).read_text())
def rows(path):
    with Path(path).open(newline='') as f: return list(csv.DictReader(f))
def canonical(url):
    u = urlsplit(url)
    host = re.sub(r'^(www|m)\.', '', u.netloc.lower())
    if host == 'boards.greenhouse.io': host = 'job-boards.greenhouse.io'
    qs = [(k,v) for k,v in parse_qsl(u.query) if not k.startswith('utm_') and k not in ('gh_src','source','pgRef')]
    return urlunsplit(('https', host, u.path.rstrip('/'), urlencode(sorted(qs)), ''))
def norm(s): return re.sub(r'[^\w]+', '', s.casefold())
def identity(j): return canonical(j['job_url'])
def company_title(j): return norm(j['company']) + ':' + norm(j['job_title'])

def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path)
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript('''CREATE TABLE IF NOT EXISTS history(url TEXT PRIMARY KEY, pair TEXT, payload TEXT);
      CREATE INDEX IF NOT EXISTS pair_idx ON history(pair);
      CREATE TABLE IF NOT EXISTS batches(run TEXT, url TEXT, result TEXT, PRIMARY KEY(run,url));
      CREATE TABLE IF NOT EXISTS fetches(endpoint TEXT PRIMARY KEY, fetched TEXT, payload TEXT);
      CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, state TEXT, payload TEXT);''')
    return db

def index(db, jobs):
    with db:
        for j in jobs: db.execute('INSERT INTO history VALUES(?,?,?) ON CONFLICT(url) DO UPDATE SET pair=excluded.pair,payload=excluded.payload', (identity(j),company_title(j),json.dumps(j,ensure_ascii=False)))

def duplicates(db, j):
    return [json.loads(x[0]) for x in db.execute('SELECT payload FROM history WHERE url=? OR pair=?', (identity(j),company_title(j)))]

def screen(j, profile):
    reasons, pauses = [], []
    status = j.get('status', '')
    legacy = j.get('country') == 'US' and any(
        legacy_sponsorship_exclusion(j.get(field))
        for field in ('status', 'sponsorship_status', 'skip_reason', 'exclusion_reason')
    )
    if ('Excluded' in status and not (legacy and legacy_sponsorship_exclusion(status))) or (status == 'Skipped' and not legacy):
        reasons.append('既有排除状态保留：' + status)
    if legacy:
        pauses.append('旧担保排除须按当前 JD 重审；同时复核其他历史限制')
        for field in ('eligibility_status', 'exclusion_reason', 'skip_reason'):
            explicit = j.get(field) or ''
            if explicit.casefold().startswith('excluded') and not legacy_sponsorship_exclusion(explicit):
                reasons.append(explicit)
    # Only explicit mandatory evidence supplied by a reviewed JD can create hard exclusions.
    # A keyword hit is a review flag, never an automatic exclusion.
    for q in j.get('verified_mandatory_requirements', []):
        if q.get('kind') in ('software_programming','game_engine_development','system_architecture','engineer_years') and q.get('quote') and q.get('source_url') == j['job_url']:
            reasons.append('Excluded - Hard Skill Requirement: '+q['quote'])
    if j.get('verified_excluded_occupation') is True: reasons.append('Excluded - Non Target Occupation')
    if j.get('verified_frequent_travel') is True: reasons.append('Excluded - Frequent Travel')
    country = j.get('country')
    auth = profile.get('work_authorization', {})
    location_tier = None
    authorization = 'Candidate work authorization not confirmed for this country'
    if country and auth.get('country') == country and auth.get('status') == 'Confirmed':
        authorization = 'Candidate-reported work authorization on file; verify exact form wording'
    else:
        pauses.append(authorization)
    if auth.get('screen_stem_opt') is True and country == 'US':
        if j.get('employer_eligibility_verified') is not True:
            pauses.append('核实 STEM OPT、E-Verify、I-983 及工时/雇佣形式')
        if block := stem_opt_block(j):
            reasons.append('STEM OPT BLOCKED: ' + block)
    salary = 'Needs Verification'
    lo, hi = j.get('salary_min'), j.get('salary_max')
    compensation = profile.get('compensation', {}).get(country, {})
    if j.get('salary_fixed_confirmed') is True:
        try:
            low, high = float(lo), float(hi)
            salary = 'Published range'
            floor = compensation.get('minimum_base')
            if floor is not None and (j.get('pay_period'), j.get('currency')) == (
                compensation.get('period'), compensation.get('currency')
            ):
                if high < float(floor):
                    reasons.append('Excluded - Salary Below Floor')
                elif low < float(floor):
                    pauses.append('薪资范围跨底线，需确认固定报价')
        except (ValueError, TypeError):
            pauses.append('薪资数值缺失')
    if salary == 'Needs Verification': pauses.append('官方固定薪资/周期未确认；不估算')
    text = j.get('required_qualifications','')
    if re.search(r'架构|编程|工程师|architecture|programming|engineer',text,re.I): pauses.append('AI复核实际硬性职责；技术团队/术语本身不构成排除')
    return dict(state='Excluded' if reasons else 'Needs user' if pauses else 'Pending', reasons=reasons, pauses=pauses, salary=salary, location_tier=location_tier, authorization=authorization, candidate_fit='未核验：等待真实简历', eligible_for_application=False)

def route(j, registry):
    family = j.get('resume_variant','').split('（')[0].strip()
    language = 'en' if j.get('country') == 'US' else 'zh'
    for r in registry['resumes']:
        p = (ROOT / r['path']).resolve()
        if not p.is_relative_to((PRIVATE / 'resumes').resolve()):
            continue
        if r.get('approved') is True and family in r.get('routes',[]) and r.get('language') == language and p.is_file() and p.suffix.lower() == '.pdf':
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            if digest == r.get('sha256'): return {'state':'Selected','path':str(p),'filename':p.name,'sha256':digest,'version':r['version']}
    return {'state':'Needs user','route':family,'language':language,'reason':'缺少已批准、哈希匹配的现有PDF'}

SENSITIVE = re.compile(r'visa|sponsor|authorization|STEM|E-Verify|salary|compensation|legal|consent|race|gender|disability|veteran|reference|签证|身份|薪资|法律|推荐|声明',re.I)

def plan(j, profile, registry, fields, site_policy):
    # V1.2 is opt-in: live semantic mappings reuse confirmed answers without
    # changing legacy screening, V4 scores, or historical preflight records.
    if site_policy.get('use_answer_bank_v12') is True:
        from application_answers import plan_fields, submission_gate
        answers = plan_fields(fields, context={'company': j['company'],
                             'job_id': j['job_id']}, root=ROOT)
        material = route(j, registry)
        checks = dict(site_policy.get('submission_checks', {}))
        checks['user_authorized'] = profile.get('application_permissions', {}).get('submit') is True
        checks['required_answers_verified'] = answers['required_answers_verified']
        checks['resume_hash_verified'] = material['state'] == 'Selected'
        gate = submission_gate(checks, site_policy.get('issues', []))
        if j.get('country') == 'US' and (block := stem_opt_block(j)):
            gate['hard_blocks'].append('STEM OPT BLOCKED: ' + block)
        gate['auto_submit_allowed'] = False
        return dict(job_id=j['job_id'], job_url=j['job_url'], resume=material,
                    **answers, **gate, submitted=False,
                    browser_execution='Local plan only; browser evidence required')
    screening=screen(j,profile)
    material = route(j, registry)
    clear, held = [], []
    allowed = {'first_name','last_name','email','phone','linkedin_url','current_location'}
    confirmed = profile.get('confirmed_form_fields', {})
    for f in fields:
        key = f.get('key','')
        value = confirmed.get(key)
        if SENSITIVE.search(f.get('label','')) or key not in allowed or value is None:
            held.append(dict(field=f, reason='敏感/未确认/未知字段：交给用户'))
        else: clear.append(dict(field=f, value=value))
    blocks = []
    blocks.extend(screening['reasons']+screening['pauses'])
    if profile.get('meta',{}).get('facts_verified_by_resume') is not True: blocks.append('真实经历/学历/技能尚未审核')
    if material['state'] != 'Selected': blocks.append(material['reason'])
    if held: blocks.append('存在待确认表单字段')
    if site_policy.get('browser_automation_allowed') is not True: blocks.append('尚无该雇主申请页面自动化许可/规则核查记录；公开读取API不等于许可提交')
    return dict(job_id=j['job_id'],job_url=j['job_url'],screen=screening,resume=material,ordinary_fields=clear,held_fields=held,blockers=blocks,state='Needs user' if blocks else 'Ready for browser review',final_submit_allowed=False,submitted=False,browser_execution='未执行',upload_verified=False)

def endpoint(provider, board):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',board): raise ValueError('Invalid public board token')
    return {'greenhouse':f'https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true','ashby':f'https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true','lever':f'https://api.lever.co/v0/postings/{board}?mode=json'}[provider]

def extract(provider, board, payload):
    items = payload if provider == 'lever' else payload['jobs']
    result = []
    for x in items:
        title = x.get('title') or x.get('text')
        url = x.get('absolute_url') or x.get('jobUrl') or x.get('hostedUrl')
        if not url or not title: continue
        text = x.get('descriptionPlain') or x.get('content') or x.get('descriptionPlainText') or x.get('description') or ''
        if provider == 'lever': text += '\n'+ '\n'.join(a.get('text','')+' '+a.get('content','') for a in x.get('lists',[]))
        result.append(dict(job_id=f'{provider}:{board}:{x.get("id",url)}',company=board,job_title=title,job_url=url,location=x.get('location',x.get('categories',{}).get('location','')),description_raw=text,required_qualifications='',country=None,salary_min=None,salary_max=None,pay_period='unknown',salary_source='原始API响应；待确认口径',compensation_raw=x.get('compensation') or x.get('salaryRange'),source_endpoint=endpoint(provider,board),listing_state='公开岗位接口返回；未来申请前重查',needs_ai=['国家与目标职业分类','必需/优先资格及硬技能判断','薪资原文口径','真实经历匹配']))
    return result

def dashboard(jobs, results, path):
    decisions = {r['job_id']:r for r in results}
    esc = lambda s: html.escape(str(s))
    body = ''
    for j in jobs:
        d = decisions.get(j['job_id'],{})
        url = urlsplit(j['job_url'])
        source = (f'<a href="{esc(j["job_url"])}" rel="noreferrer">原始 JD</a>'
                  if url.scheme in ('http', 'https') and url.hostname else '无可用链接')
        notes = '；'.join(d.get('reasons', []) + d.get('pauses', []))
        values = (j['company'], j['job_title'], j.get('country') or '未知',
                  j.get('status', 'Pending'), d.get('state', '未评估'),
                  j.get('salary_original') or '未知', notes)
        body += '<tr>' + ''.join(f'<td>{esc(value)}</td>' for value in values) + f'<td>{source}</td></tr>'
    atomic(path, '<!doctype html><meta charset="utf-8"><title>ApplyPilot V3 本地检查</title><style>body{font:16px system-ui;margin:30px;color:#24334a}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ddd;padding:10px;text-align:left}th{background:#233b61;color:white}</style><h1>ApplyPilot V3 本地检查</h1><p>旧状态保留，V3结果为本地重新评估。无外部脚本、上传或提交功能。</p><table><tr><th>公司</th><th>岗位</th><th>国家</th><th>原状态</th><th>V3检查</th><th>薪资原文</th><th>待核实事项</th><th>来源</th></tr>'+body+'</table>')

def main():
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['review','batch','history','fetch'])
    p.add_argument('--run', default='v3-initial')
    p.add_argument('--limit',type=int,default=5)
    p.add_argument('--query',default='')
    p.add_argument('--provider',choices=['greenhouse','ashby','lever'])
    p.add_argument('--board')
    p.add_argument('--input', help='Optional ATS staging JSON for a small new-record review queue')
    a = p.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', a.run):
        p.error('Invalid run label')
    if a.action == 'fetch' and not (a.provider and a.board):
        p.error('fetch requires --provider and --board')
    os.umask(0o077)
    state = PRIVATE/'v3'
    state.mkdir(exist_ok=True,mode=0o700)
    import fcntl
    lock=(state/'pipeline.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
    db = connect(state/'index.sqlite3')
    jobs = rows(PRIVATE/'dashboard/job_pool.csv')
    # This is a rebuildable lookup index, never the authoritative job state.
    with db: db.execute('DELETE FROM history')
    index(db,jobs)
    profile = load(PRIVATE/'candidate_profile.json')
    if a.action == 'history':
        print(json.dumps([j for j in jobs if a.query.casefold() in json.dumps(j,ensure_ascii=False).casefold()],ensure_ascii=False,indent=2)); return
    if a.action == 'fetch':
        url = endpoint(a.provider,a.board)
        cached = db.execute('SELECT fetched,payload FROM fetches WHERE endpoint=?',(url,)).fetchone()
        if cached and (datetime.now(timezone.utc)-datetime.fromisoformat(cached[0])).total_seconds()<86400:
            payload=json.loads(cached[1])
            requests=0
        else:
            requests=1
            # One GET, timeout, no redirects, no cookies, no retries on 403/429/CAPTCHA.
            from urllib.request import build_opener, HTTPRedirectHandler
            class NoRedirect(HTTPRedirectHandler):
                def redirect_request(self,*args,**kwargs): return None
            with build_opener(NoRedirect).open(Request(url,headers={'User-Agent':'JobAgent-local-public-reader/3.0'}),timeout=20) as r:
                if 'json' not in r.headers.get('Content-Type',''): raise ValueError('Not JSON; stop, do not bypass')
                raw=r.read(20_000_001)
                if len(raw)>20_000_000: raise ValueError('Response limit exceeded')
                payload=json.loads(raw)
            with db: db.execute('INSERT OR REPLACE INTO fetches VALUES(?,?,?)',(url,datetime.now(timezone.utc).isoformat(),json.dumps(payload)))
        # Staging only. Never auto-claim these are qualified or overwrite operational records.
        new=[j for j in extract(a.provider,a.board,payload) if not duplicates(db,j)]
        save(state/f'{a.provider}-{a.board}-staging.json',dict(source=url,jobs=new,raw=payload))
        print(json.dumps({'staged':len(new),'network_requests':requests,'applications':0})); return
    if not 3 <= a.limit <= 5: raise ValueError('Batch size must be 3–5')
    results=[]
    work=jobs
    if a.input:
        work=[j for j in load(a.input)['jobs'] if not duplicates(db,j)]
        work.sort(key=lambda j: -j.get('search_weight',0.25))
    if a.action == 'batch': work=work[:a.limit]
    for j in work:
        fingerprint=hashlib.sha256(json.dumps([j,profile,load(PRIVATE/'v3_policy.json'),hashlib.sha256(Path(__file__).read_bytes()).hexdigest()],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        cached=db.execute('SELECT result FROM batches WHERE run=? AND url=?',(a.run,identity(j))).fetchone()
        if cached and json.loads(cached[0]).get('input_fingerprint')==fingerprint:
            results.append(json.loads(cached[0])); continue
        result=dict(job_id=j['job_id'],input_fingerprint=fingerprint,**screen(j,profile))
        if j.get('needs_ai'): result.update(state='Needs AI review', ai_tasks=j['needs_ai'])
        with db: db.execute('INSERT OR REPLACE INTO batches VALUES(?,?,?)',(a.run,identity(j),json.dumps(result,ensure_ascii=False)))
        results.append(result)
        save(state/(a.run+'-progress.json'),results)
    save(state/(a.run+'-progress.json'),results)
    dashboard(work,results,ROOT/'outputs/v3/index.html')
    if a.action == 'review':
        registry=load(PRIVATE/'resume_registry.json')
        tests=work[:a.limit]
        fields=[{'key':'first_name','label':'First name','required':True},{'key':'email','label':'Email','required':True},{'key':'sponsorship','label':'Future visa sponsorship','required':True}]
        plans=[plan(j,profile,registry,fields,{}) for j in tests]
        save(state/'application-preflight.json',dict(kind='本地前置检查；字段是模拟检查清单，非实时表单',plans=plans,real_browser_attempts=0,submissions=0))
    print(json.dumps({'reviewed':len(results),'historical_records':len(jobs),'application_attempts':0}))

if __name__ == '__main__': main()
