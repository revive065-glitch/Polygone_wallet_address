# -*- coding: utf-8 -*-
"""SUT 순매수·순매도 집계 (조회만 함)
- Gate.io SUT_USDT 공개 체결 (taker 방향: buy = 시장가 매수, sell = 시장가 매도)
- 유니스왑 V3 1% 풀, V4 5% 풀 스왑 (풀에서 SUT가 나가면 매수, 들어오면 매도)
날짜는 한국 시간(KST) 기준. 결과: data/flow.json
처음 실행하면 최근 30일(Gate 공개 체결 보관 한도)을 읽고, 이후에는 이어서 읽는다.
GitHub Actions(.github/workflows/flow.yml)가 매시간 실행. 노트북에서도: python tools/build_flow.py
"""
import os, json, time, datetime, requests

_kf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "etherscan_key.txt")   # 노트북용 (git 제외)
KEY = os.environ.get("ETHERSCAN_KEY") or (open(_kf).read().strip() if os.path.exists(_kf) else "")
if not KEY: raise SystemExit("ETHERSCAN_KEY 환경변수 또는 tools/etherscan_key.txt 가 필요합니다")
V3_POOL = "0x092295c92bab5e734c4a60dbc0f0ffdcdfc4e165"
V3_SWAP = "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"
V4_PM = "0x67366782805870060151383f4bbff9dab53e5cd6"
V4_SWAP = "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f"
V4_POOL = "0xc4015b4b29fa982362bd009d9384d1484fdd1ff311342a21f092450886ce60b0"   # SUT/USDT0 5%
GATE = "https://api.gateio.ws/api/v4/spot/trades"
START_DAYS = 29          # 처음 실행 시 거슬러 읽을 일수 (Gate 공개 체결은 30일까지만 조회됨)
HOUR_KEEP = 7 * 24       # 시간별 자료 보관 시간
BIG_SUT = 5_000          # 큰 체결 기준 (SUT, 한 번 체결 기준)
BIG_KEEP_DAYS = 7

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "data", "flow.json")
KST = datetime.timezone(datetime.timedelta(hours=9))
M = 1 << 256
S = lambda x: x - M if x >= (1 << 255) else x
SRC = ("gate", "v3", "v4")


def kday(ts): return datetime.datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")
def khour(ts): return datetime.datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H")


def es(**p):
    p.update(chainid=137, apikey=KEY)
    for _ in range(8):
        try:
            r = requests.get("https://api.etherscan.io/v2/api", params=p, timeout=60).json()
            res = r.get("result")
            if isinstance(res, list): time.sleep(0.22); return res
            if "No " in str(r.get("message", "")) + str(res): return []
            if isinstance(res, str) and res.isdigit(): return res
        except Exception:
            pass
        time.sleep(2)
    raise RuntimeError("etherscan 실패")


def gate(params, url=GATE):
    last = ""
    for _ in range(8):
        try:
            r = requests.get(url, params=params, timeout=30)
            if r.status_code == 200: return r.json()
            if r.status_code == 429: time.sleep(3); continue
            last = f"HTTP {r.status_code} {r.text[:160]}"
            if r.status_code in (403, 451): break      # 지역 차단 등: 재시도해도 소용없음
        except Exception as e:
            last = repr(e)[:160]
        time.sleep(2)
    raise RuntimeError("gate 실패: " + last)


# ── 상태 ──────────────────────────────────────────────
st = json.load(open(OUT, encoding="utf-8")) if os.path.exists(OUT) else {}
days = st.get("days", {}); hours = st.get("hours", {}); big = st.get("big", [])
cur = st.get("cursor", {})
px_hour = st.get("px_hour", {})   # 시간별 종가 (KST)
errors = {}
now = int(time.time())


def add(ts, src, side, sut, usdt):
    """side: 1 매수, -1 매도"""
    for book, k in ((days, kday(ts)), (hours, khour(ts))):
        d = book.setdefault(k, {})
        a = d.setdefault(src, [0, 0, 0, 0, 0, 0])   # 매수SUT, 매도SUT, 매수USDT, 매도USDT, 매수건, 매도건
        i = 0 if side > 0 else 1
        a[i] += sut; a[2 + i] += usdt; a[4 + i] += 1
    if sut >= BIG_SUT:
        big.append([ts, src, side, round(sut), round(usdt, 2)])


# ── Gate ──────────────────────────────────────────────
def run_gate():
    last_id = int(cur.get("gate_id", 0)); t0 = int(cur.get("gate_ts", now - START_DAYS * 86400))
    end = now - 30; n = 0; price = None

    def window(a, b):
        nonlocal n, last_id
        rows = gate({"currency_pair": "SUT_USDT", "limit": 1000, "from": a, "to": b})
        if len(rows) >= 1000 and b - a > 1:
            m = (a + b) // 2
            return window(a, m) + window(m + 1, b)
        return rows

    a = t0; best = (last_id, t0); buf = []
    while a <= end:
        b = min(a + 3600 - 1, end)
        rows = window(a, b)
        for x in rows:
            i = int(x["id"])
            if i <= last_id: continue
            ts = int(x["create_time"]); amt = float(x["amount"]); px = float(x["price"])
            buf.append((ts, 1 if x["side"] == "buy" else -1, amt, amt * px)); n += 1
            if i > best[0]: best = (i, ts)
        a = b + 1
        time.sleep(0.06)
    for t in buf: add(t[0], "gate", *t[1:])          # 끝까지 읽은 뒤에만 반영 (중간 실패 시 중복 방지)
    cur["gate_id"], cur["gate_ts"] = best[0], best[1]
    p = gate({"currency_pair": "SUT_USDT", "limit": 1})
    return n, float(p[0]["price"]) if p else None


# ── 유니스왑 ──────────────────────────────────────────
def logs(address, topic0, topic1, start_block):
    out = {}; b = start_block
    while True:
        q = dict(module="logs", action="getLogs", address=address, topic0=topic0, fromBlock=b, toBlock=99999999, page=1, offset=1000)
        if topic1: q.update(topic1=topic1, topic0_1_opr="and")
        r = es(**q)
        if not r: break
        for x in r: out[(x["transactionHash"], int(x["logIndex"], 16) if x["logIndex"] != "0x" else 0)] = x
        if len(r) < 1000: break
        nb = max(int(x["blockNumber"], 16) for x in r)
        if nb == b: break
        b = nb
    return out


def run_pool(src, address, topic0, topic1):
    key_b, key_seen = f"{src}_block", f"{src}_seen"
    if key_b in cur:
        b = int(cur[key_b]); seen = set(cur.get(key_seen, []))
    else:
        b = int(es(module="block", action="getblocknobytime", timestamp=now - START_DAYS * 86400, closest="after")); seen = set()
    rows = logs(address, topic0, topic1, b)
    n = 0; maxb = b; price = None; last = (0, 0)
    for (h, li), x in sorted(rows.items(), key=lambda kv: (int(kv[1]["blockNumber"], 16), kv[0][1])):
        k = f"{h}:{li}"
        if k in seen: continue
        d = x["data"][2:]; w = lambda i: int(d[64 * i:64 * i + 64], 16)
        a0, a1 = S(w(0)) / 1e18, S(w(1)) / 1e6
        if src == "v3":      # 풀 입장: a0<0 이면 풀에서 SUT가 나감 = 매수
            side = 1 if a0 < 0 else -1
            sp = w(2)
        else:                # V4: 스왑하는 사람 입장: a0>0 이면 SUT를 받음 = 매수
            side = 1 if a0 > 0 else -1
            sp = w(2)
        if a0 == 0: continue
        ts = int(x["timeStamp"], 16)
        add(ts, src, side, abs(a0), abs(a1)); n += 1
        bn = int(x["blockNumber"], 16)
        if bn > maxb: maxb = bn
        if (bn, li) >= last: last = (bn, li); price = (sp / 2 ** 96) ** 2 * 1e12
        if src == "v3": pool_px[khour(ts)] = round((sp / 2 ** 96) ** 2 * 1e12, 5)
    cur[key_b] = maxb
    cur[key_seen] = [f"{h}:{li}" for (h, li), x in rows.items() if int(x["blockNumber"], 16) == maxb]
    return n, price


def krw():
    try:
        return float(requests.get("https://api.upbit.com/v1/ticker", params={"markets": "KRW-USDT"}, timeout=15).json()[0]["trade_price"])
    except Exception:
        return st.get("krw")


pool_px = {}


def safe(name, fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        errors[name] = str(e)[:300]; print("실패", name, errors[name])
        return 0, None


def candles():
    """Gate 1시간봉 → 시간별 종가 (KST 시각 기준)"""
    rows = gate({"currency_pair": "SUT_USDT", "interval": "1h", "limit": 24 * 31}, "https://api.gateio.ws/api/v4/spot/candlesticks")
    for r in rows: px_hour[khour(int(r[0]))] = float(r[2])
    return len(rows), None


ng, pg = safe("gate", run_gate)
n3, p3 = safe("v3", run_pool, "v3", V3_POOL, V3_SWAP, None)
n4, p4 = safe("v4", run_pool, "v4", V4_PM, V4_SWAP, V4_POOL)
nc, _ = safe("gate_candles", candles)
if "gate_candles" in errors:                 # Gate 시세를 못 받으면 V3 풀 마지막 체결가로 채움
    for k, v in pool_px.items(): px_hour.setdefault(k, v)
print(f"새 체결: gate {ng}, v3 {n3}, v4 {n4}, 시간봉 {nc}")
# 일별 시가·종가·고가·저가 (KST 하루, 시간별 종가 기준)
px_day = {}
for k in sorted(px_hour):
    d = px_day.setdefault(k[:10], [px_hour[k]] * 4)   # 시가, 종가, 고가, 저가
    d[1] = px_hour[k]; d[2] = max(d[2], px_hour[k]); d[3] = min(d[3], px_hour[k])

# 정리: 시간별·큰 체결은 최근 것만, 숫자 반올림
cut_h = khour(now - HOUR_KEEP * 3600)
hours = {k: v for k, v in hours.items() if k >= cut_h}
big = sorted([b for b in big if b[0] >= now - BIG_KEEP_DAYS * 86400], key=lambda b: -b[0])[:300]
rnd = lambda book: {k: {s: [round(v, 2) for v in a] for s, a in d.items()} for k, d in sorted(book.items())}
price = st.get("price", {})
if pg: price["gate"] = pg
if p3: price["v3"] = round(p3, 5)
if p4: price["v4"] = round(p4, 5)
out = dict(updated=now, updated_kst=datetime.datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M"),
           krw=krw(), price=price, days=rnd(days), hours=rnd(hours), big=big, cursor=cur,
           px_hour={k: v for k, v in sorted(px_hour.items()) if k >= khour(now - 120 * 86400)}, px_day=px_day, errors=errors,
           note="매수/매도 = 시장가로 먼저 주문한 쪽(taker) 기준. 배열 = [매수SUT, 매도SUT, 매수USDT, 매도USDT, 매수건, 매도건]")
json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
print("저장", OUT, "일수", len(out["days"]), "오류", errors or "없음")
