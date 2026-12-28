import json
from app.db import now
from .conftest import add_user, add_key, CSRF


def seed(env):
    uid=add_user(env,email='keys@example.com')
    other=add_user(env,email='other@example.com')
    _,a=add_key(env,uid,name='Production')
    _,b=add_key(env,uid,name='Agent')
    _,idle=add_key(env,uid,name='Unused')
    _,revoked=add_key(env,uid,name='Old key')
    _,foreign=add_key(env,other,name='Other user secret name')
    with env.db.tx() as c:
        c.execute("UPDATE api_keys SET status='revoked' WHERE id=?",(revoked,))
        for rid,k,u,pt,ct,cost,meta,estimated in [
            ('a1',a,uid,100,50,1000,{'project':'shop','purpose':'support','client':'opencode','called_tools':['read_file','edit_file','read_file']},0),
            ('b1',b,uid,200,70,2000,{'project':'api','purpose':'coding','client':'codex','called_tools':['read_file']},1),
            ('r1',revoked,uid,10,5,50,{},0),
            ('f1',foreign,other,9999,9999,9999,{'project':'private-project'},0)]:
            c.execute('''INSERT INTO usage_logs(request_id,user_id,key_id,model,endpoint,prompt_tokens,completion_tokens,cost,status_code,stream,estimated,created_at,attribution)
                VALUES (?,?,?,'sable-3.5','chat/completions',?,?,?,200,0,?,?,?)''',(rid,u,k,pt,ct,cost,estimated,now(),json.dumps(meta)))
    return uid,a,b,idle,revoked,foreign


def login(env,email='keys@example.com'):
    r=env.client.post('/portal/auth/login',headers=CSRF,json={'email':email,'password':'parol-12345'})
    assert r.status_code==200


def test_user_analytics_is_scoped_and_counts_each_key(env):
    uid,a,b,idle,revoked,foreign=seed(env);login(env)
    r=env.client.get('/portal/usage/analytics');assert r.status_code==200
    d=r.json();keys={k['id']:k for k in d['keys']}
    assert set(keys)=={a,b,idle,revoked} and keys[idle]['requests']==0
    assert keys[a]['prompt_tokens']==100 and keys[b]['completion_tokens']==70
    assert keys[revoked]['status']=='revoked'
    assert d['totals']['prompt_tokens']==310 and d['totals']['cost']==3050
    assert d['totals']['estimated_tokens']==270
    text=r.text
    assert 'Other user secret name' not in text and 'private-project' not in text
    for key in keys.values():
        assert 'key_hash' not in key and 'secret_enc' not in key and 'email' not in key
    assert sum(x['prompt_tokens'] for x in d['daily'])==310 and len(d['daily'])==30


def test_selected_key_filters_daily_models_and_attribution(env):
    uid,a,b,idle,revoked,foreign=seed(env);login(env)
    d=env.client.get(f'/portal/usage/analytics?key_id={a}&days=7').json()
    assert d['totals']['prompt_tokens']==100 and len(d['daily'])==7
    assert {k['id'] for k in d['keys']}=={a,b,idle,revoked}
    assert {m['label'] for m in d['dimensions']['project']}=={'shop'}
    assert sum(x['prompt_tokens'] for x in env.client.get(f'/portal/usage/daily?key_id={a}').json()['items'])==100
    assert sum(x['prompt_tokens'] for x in env.client.get(f'/portal/usage/models?key_id={a}').json()['items'])==100
    assert env.client.get(f'/portal/usage/analytics?key_id={foreign}').status_code==404
    assert env.client.get('/portal/usage/analytics?key_id=999999').status_code==404


def test_multiple_tool_groups_are_explicitly_nonadditive_and_deduplicated(env):
    _,a,*_=seed(env);login(env)
    d=env.client.get(f'/portal/usage/analytics?key_id={a}').json()
    tools={r['label']:r for r in d['dimensions']['tool']}
    assert not d['tool_tokens_additive']
    assert tools['read_file']['requests']==1 and tools['read_file']['prompt_tokens']==100
    assert tools['edit_file']['prompt_tokens']==100
    assert d['totals']['prompt_tokens']==100


def test_admin_can_filter_account_or_key_but_user_cannot_access_global_analytics(env):
    uid,a,b,idle,revoked,foreign=seed(env);login(env)
    assert env.client.get('/portal/admin/usage/analytics').status_code==403
    add_user(env,email='admin@example.com',role='admin');login(env,'admin@example.com')
    d=env.client.get(f'/portal/admin/usage/analytics?user_id={uid}').json()
    assert {k['id'] for k in d['keys']}=={a,b,idle,revoked}
    assert all(k['email']=='keys@example.com' for k in d['keys'])
    assert env.client.get(f'/portal/admin/usage/analytics?user_id={uid}&key_id={foreign}').status_code==404
    assert env.client.get(f'/portal/admin/usage?key_id={a}').json()['total']==1


def test_analytics_auth_and_empty_period(env):
    assert env.client.get('/portal/usage/analytics').status_code==401
    add_user(env,email='keys@example.com');login(env)
    d=env.client.get('/portal/usage/analytics?days=900').json()
    assert d['totals']['requests']==0 and d['keys']==[] and len(d['daily'])==90


def test_prompt_cache_counters_are_scoped_by_key_and_account(env):
    _, a, b, _, _, foreign = seed(env)
    for key, read, written in [(a, 60, 10), (b, 40, 5), (foreign, 9000, 500)]:
        row = env.db.one("SELECT id, attribution FROM usage_logs WHERE key_id=?", (key,))
        meta = {**json.loads(row["attribution"]), "prompt_cache_read_tokens": read,
                "prompt_cache_write_tokens": written}
        env.db.conn().execute("UPDATE usage_logs SET attribution=? WHERE id=?", (json.dumps(meta), row["id"]))
    login(env)
    data = env.client.get(f"/portal/usage/analytics?key_id={a}").json()
    assert data["totals"]["prompt_cache_read_tokens"] == 60
    assert data["totals"]["prompt_cache_write_tokens"] == 10
    assert sum(r["prompt_cache_read_tokens"] for r in data["daily"]) == 60
    assert {r["id"]: r["prompt_cache_read_tokens"] for r in data["keys"]}[b] == 40
    assert foreign not in {r["id"] for r in data["keys"]}


def test_dashboards_count_todays_scoped_cache_and_handle_missing_measurements(env):
    _, a, b, _, revoked, foreign = seed(env)
    for key, read, write in [(a, 60, 10), (b, 250, 0), (foreign, 9000, 500)]:
        env.db.conn().execute("UPDATE usage_logs SET attribution=? WHERE key_id=?",
                              (json.dumps({"prompt_cache_read_tokens": read, "prompt_cache_write_tokens": write}), key))
    env.db.conn().execute("UPDATE usage_logs SET created_at=created_at-86400 WHERE key_id=?", (revoked,))
    login(env)
    user = env.client.get("/portal/usage/daily?days=2").json()["items"][-1]
    assert (user["prompt_tokens"], user["completion_tokens"]) == (300, 120)
    assert (user["prompt_cache_read_tokens"], user["prompt_cache_write_tokens"]) == (60, 10)
    assert (user["prompt_cache_measured_input_tokens"], user["prompt_cache_write_reports"]) == (100, 1)
    no_cache = env.client.get(f"/portal/usage/daily?days=1&key_id={b}").json()["items"][0]
    assert no_cache["prompt_cache_measured_input_tokens"] == 0

    admin_id = add_user(env, role="admin")
    login(env, env.db.scalar("SELECT email FROM users WHERE id=?", (admin_id,)))
    admin = env.client.get("/portal/admin/stats?days=2").json()["daily"][-1]
    assert admin["prompt_tokens"] == 10299 and admin["prompt_cache_read_tokens"] == 9060
    assert admin["prompt_cache_measured_input_tokens"] == 10099
    assert admin["prompt_cache_write_reports"] == 2


def test_writing_speed_is_the_middle_of_real_chat_answers(env):
    """A picture's invented tokens, a failure and a few-word answer say nothing about speed."""
    uid = add_user(env, email="keys@example.com"); _, a = add_key(env, uid, name="Speed"); login(env)
    url = "/portal/usage/analytics?days=7"
    assert env.client.get(url).json()["totals"]["writing_speed"] is None
    with env.db.tx() as c:
        for i, (model, endpoint, tokens, ms, code) in enumerate([
                ("sable-3.5", "chat/completions", 800, 4000, 200), ("sable-3.5", "chat/completions", 4000, 20000, 200),
                ("sable-4", "chat/completions", 300, 3000, 200), ("sable-4", "chat/completions", 15, 1000, 200),
                ("sable-4", "chat/completions", 900, 1000, 502), ("sable-4", "chat/completions", 900, 0, 200),
                ("sable-image", "images/generations", 1000000, 1000, 200)]):
            c.execute("""INSERT INTO usage_logs(request_id,user_id,key_id,model,endpoint,prompt_tokens,completion_tokens,cost,
                status_code,stream,estimated,created_at,latency_ms,attribution) VALUES (?,?,?,?,?,10,?,1,?,0,0,?,?,'{}')""",
                (f"s{i}", uid, a, model, endpoint, tokens, code, now(), ms))
    d = env.client.get(url).json()
    speed = {m["label"]: m["writing_speed"] for m in d["dimensions"]["model"]}
    assert speed == {"sable-3.5": 200, "sable-4": 100, "sable-image": None}
    assert d["totals"]["writing_speed"] == 200 and d["keys"][0]["writing_speed"] == 200
    assert d["daily"][-1]["writing_speed"] == 200 and d["daily"][0]["writing_speed"] is None
    daily = env.client.get("/portal/usage/daily?days=2").json()["items"]
    assert [x["writing_speed"] for x in daily] == [None, 200]
