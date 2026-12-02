"""内置示例：首次启动播种示例库、示例文件与几条示例流程，让新装实例开箱就有东西可点。

- **示例库** `data/demo/shop.sqlite3`（customers / orders 两张表，两百来条订单，
  固定随机种子、每次生成内容相同；另含 quotes / trades 两张小表供 ASOF 示例用）。
- **示例文件** `data/demo/channel_cost.csv`（渠道投放成本）与
  `data/demo/parts/*.parquet`（订单分片，演示「目录/通配」导入）。
- **示例工作区** `data/analysis/demo.duckdb`（`sales_daily` 宽表 + 指向分片的
  `orders_all` 视图）——切到该连接即可右键「数据画像」、导出 Parquet。
- **示例流程**四类，覆盖全部 18 类节点。数据源一律用预装的 CSV/Parquet 文件节点，
  不依赖任何数据库连接——刚装好的实例没有 `demo` 项目也能直接跑：
  1. 「渠道ROI分析」：取数 ×2 + 文件源 → 过滤 → JOIN → 聚合 → SQL → 输出（柱状图）。
  2. 「时序趋势与窗口」：取数 → SQL（字符串时间转 TIMESTAMP）→ 时序分桶 →
     窗口累计 → 输出（折线图）。
  3. 「时点关联（ASOF）」：取数 ×2 → ASOF JOIN（每笔成交匹配当时最近的报价）→ 输出。
  4. 「数据画像与宽表」：文件源（目录）→ 质量画像 / 聚合 + 逆透视 / 抽样 → 三个输出。
  5. 「渠道漏斗转化」：事件文件 → 按步骤去重计数 → 窗口取首行与上一行 → 转化率 → 漏斗图。
  6. 「用户分层（RFM）」：过滤已付订单 → 按用户聚合 R/F/M → 子查询算分档 → 占比 → 柱状图。
  7. 「日销售波动预警」：按天汇总 → 窗口取前一日 → 算环比 → 过滤超过 40% 的日子 + 趋势折线。

取数节点引用连接 `demo/shop`；换环境使用时在画布上点开取数节点改成自己的连接即可——
模板价值在于结构。
"""

from __future__ import annotations

import csv
import random
import sqlite3
from pathlib import Path

EXAMPLE_NAME = "示例 · 渠道ROI分析"
TS_EXAMPLE_NAME = "示例 · 时序趋势与窗口"
ASOF_EXAMPLE_NAME = "示例 · 时点关联（ASOF）"
PROFILE_EXAMPLE_NAME = "示例 · 数据画像与宽表"
FUNNEL_EXAMPLE_NAME = "示例 · 渠道漏斗转化"
RFM_EXAMPLE_NAME = "示例 · 用户分层（RFM）"
DOD_EXAMPLE_NAME = "示例 · 日销售波动预警"
EXAMPLE_NAMES = (EXAMPLE_NAME, TS_EXAMPLE_NAME, ASOF_EXAMPLE_NAME, PROFILE_EXAMPLE_NAME,
                 FUNNEL_EXAMPLE_NAME, RFM_EXAMPLE_NAME, DOD_EXAMPLE_NAME)
# 后加入的示例：老库升级时补装这几条，但用户手动删掉的早期示例不会被复活
LATE_EXAMPLE_NAMES = (FUNNEL_EXAMPLE_NAME, RFM_EXAMPLE_NAME, DOD_EXAMPLE_NAME)

EXAMPLE_WORKSPACE = "ws1"
EXAMPLE_CONN = "demo/shop"                 # 示例连接（可选）：流程本身用文件节点，不依赖它
EXAMPLE_CSV_REL = "demo/channel_cost.csv"  # 相对 data 目录
DEMO_DB_REL = "demo/shop.sqlite3"          # 相对 data 目录
DEMO_PARTS_REL = "demo/parts"              # 相对 data 目录：分片 Parquet（目录导入示例）
DEMO_WS = "demo"                           # 示例分析工作区名

# 渠道集合要与示例库 orders.channel 一致，否则 ROI 那步 JOIN 出来是空表
CHANNELS = ("social", "paid_search", "referral", "email", "organic")
EXAMPLE_CSV = "channel,cost_total\n" + "".join(
    f"{ch},{cost}\n" for ch, cost in zip(CHANNELS, (3200, 2600, 900, 700, 400)))

EXAMPLE_CHART = {"view": "chart", "type": "bar", "x": "channel", "y": "revenue", "agg": ""}
TREND_CHART = {"view": "chart", "type": "line", "x": "ts", "y": "revenue", "agg": "sum"}

_DEMO_SEED = 20260716
_DEMO_CUSTOMERS = 40
_DEMO_ORDERS = 200
_CITIES = ("Shanghai", "Beijing", "Shenzhen", "Hangzhou", "Chengdu", "Wuhan")

# ASOF 示例用的行情数据：三个品种、十天的日报价与若干笔成交
_QUOTE_SYMS = {"AAPL": 190.0, "MSFT": 420.0, "TSLA": 250.0}
_QUOTE_DAYS = 10


def _demo_rows(seed: int = _DEMO_SEED) -> tuple[list[tuple], list[tuple]]:
    """确定性生成客户与订单行：同一个种子永远得到同一份数据，示例截图/文档才对得上。"""
    rnd = random.Random(seed)
    customers = [
        (i, f"user{i:03d}", rnd.choice(_CITIES), 1 if rnd.random() < 0.85 else 0,
         f"2026-0{rnd.randint(1, 6)}-{rnd.randint(1, 28):02d}")
        for i in range(1, _DEMO_CUSTOMERS + 1)
    ]
    # 渠道权重：社交与付费搜索订单多，自然流量少——让柱状图有明显高低
    weights = (34, 28, 14, 14, 10)
    statuses = ("paid",) * 8 + ("refunded", "pending")
    orders = []
    for i in range(1, _DEMO_ORDERS + 1):
        ch = rnd.choices(CHANNELS, weights=weights)[0]
        amount = round(rnd.uniform(20, 900), 2)
        orders.append((i, rnd.randint(1, _DEMO_CUSTOMERS), ch, amount, rnd.choice(statuses),
                       f"2026-07-{rnd.randint(1, 28):02d} {rnd.randint(8, 22):02d}:"
                       f"{rnd.randint(0, 59):02d}:00"))
    return customers, orders


def _market_rows(seed: int = _DEMO_SEED + 7) -> tuple[list[tuple], list[tuple]]:
    """确定性的报价与成交：报价按天走，成交落在当天报价附近；ASOF 示例才能跑出可解释的结果。"""
    rnd = random.Random(seed)
    quotes: list[tuple] = []
    prices: dict[str, list[float]] = {}
    for sym, base in _QUOTE_SYMS.items():
        px = base
        series = []
        for day in range(1, _QUOTE_DAYS + 1):
            px = round(px * (1 + rnd.uniform(-0.02, 0.02)), 2)
            series.append(px)
            quotes.append((sym, f"2026-07-{day:02d} 09:30:00", px))
        prices[sym] = series
    trades: list[tuple] = []
    tid = 1
    for sym, series in prices.items():
        for day in range(1, _QUOTE_DAYS + 1):
            for _ in range(2):
                ts = f"2026-07-{day:02d} {rnd.randint(10, 15):02d}:{rnd.randint(0, 59):02d}:00"
                px = round(series[day - 1] * (1 + rnd.uniform(-0.01, 0.01)), 2)
                trades.append((tid, sym, ts, rnd.randint(1, 500), px))
                tid += 1
    return quotes, trades


_FUNNEL_STEPS = (("visit", 1.0), ("add_cart", 0.62), ("order", 0.42), ("pay", 0.78))


def _event_rows(seed: int = _DEMO_SEED + 11) -> list[tuple]:
    """确定性生成漏斗事件：访问 → 加购 → 下单 → 支付，每一级按比例流失。

    同一用户的时间戳递增，保证「先进后出」的自然顺序；漏斗图各层人数才单调递减。
    """
    rnd = random.Random(seed)
    rows: list[tuple] = []
    for uid in range(1, 301):
        day = f"2026-07-{rnd.randint(1, 28):02d}"
        hh, mm = rnd.randint(8, 20), rnd.randint(0, 59)
        for step, keep in _FUNNEL_STEPS:
            if rnd.random() > keep:
                break
            rows.append((uid, step, f"{day} {hh:02d}:{mm:02d}:{rnd.randint(0, 59):02d}"))
            mm = (mm + rnd.randint(1, 20)) % 60
            if mm < 20:
                hh = min(hh + 1, 23)
    return rows


def _ensure_market_tables(path: Path) -> None:
    """给示例库补上行情表（旧版本装过的库只有 customers/orders），空表才填数据。"""
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS quotes (
                sym   TEXT NOT NULL,
                ts    TEXT NOT NULL,
                price REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trades (
                id  INTEGER PRIMARY KEY,
                sym TEXT NOT NULL,
                ts  TEXT NOT NULL,
                qty INTEGER NOT NULL,
                px  REAL NOT NULL
            );
            """
        )
        quotes, trades = _market_rows()
        if not conn.execute("SELECT count(*) FROM quotes").fetchone()[0]:
            conn.executemany("INSERT INTO quotes VALUES (?,?,?)", quotes)
        if not conn.execute("SELECT count(*) FROM trades").fetchone()[0]:
            conn.executemany("INSERT INTO trades VALUES (?,?,?,?,?)", trades)
        conn.commit()
    finally:
        conn.close()


def seed_demo_db(data_dir: str | Path) -> Path:
    """在 data 目录下生成示例 SQLite 库（已存在则补行情表），返回其路径。"""
    path = Path(data_dir) / DEMO_DB_REL
    if path.exists():
        _ensure_market_tables(path)
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    customers, orders = _demo_rows()
    tmp = path.with_suffix(".tmp")
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(
            """
            CREATE TABLE customers (
                id         INTEGER PRIMARY KEY,
                name       TEXT NOT NULL,
                city       TEXT,
                active     INTEGER NOT NULL DEFAULT 1,
                created_at TEXT
            );
            CREATE TABLE orders (
                id         INTEGER PRIMARY KEY,
                uid        INTEGER NOT NULL REFERENCES customers(id),
                channel    TEXT NOT NULL,
                amount     REAL NOT NULL,
                status     TEXT NOT NULL,
                created_at TEXT
            );
            CREATE INDEX idx_orders_uid ON orders(uid);
            CREATE INDEX idx_orders_channel ON orders(channel);
            """
        )
        conn.executemany("INSERT INTO customers VALUES (?,?,?,?,?)", customers)
        conn.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?)", orders)
        conn.commit()
    finally:
        conn.close()
    tmp.replace(path)
    _ensure_market_tables(path)
    return path


def _write_csv(path: Path, header: list[str], rows: list[tuple]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def seed_demo_files(data_dir: str | Path) -> dict[str, Path]:
    """把示例数据写成 CSV 文件：示例流程用文件节点读它们，不依赖任何数据库连接。

    内容由固定种子生成，和示例库一致；已存在则不覆盖，用户改过的文件保留。
    """
    base = Path(data_dir) / "demo"
    customers, orders = _demo_rows()
    quotes, trades = _market_rows()
    paths = {
        "orders": base / "orders.csv",
        "customers": base / "customers.csv",
        "quotes": base / "quotes.csv",
        "trades": base / "trades.csv",
        "cost": base / EXAMPLE_CSV_REL.split("/", 1)[1],
        "events": base / "events.csv",
    }
    specs = {
        "orders": (["id", "uid", "channel", "amount", "status", "created_at"], orders),
        "customers": (["id", "name", "city", "active", "created_at"], customers),
        "quotes": (["sym", "ts", "price"], quotes),
        "trades": (["id", "sym", "ts", "qty", "px"], trades),
        "events": (["uid", "step", "ts"], _event_rows()),
    }
    for key, (header, rows) in specs.items():
        if not paths[key].exists():
            _write_csv(paths[key], header, rows)
    if not paths["cost"].exists():
        _write_csv(paths["cost"], ["channel", "cost_total"],
                   list(zip(CHANNELS, (3200, 2600, 900, 700, 400))))
    return paths


def seed_demo_parts(data_dir: str | Path) -> Path | None:
    """把示例订单切成两份 Parquet（`demo/parts/`），演示目录/通配导入；DuckDB 不可用则跳过。"""
    parts = Path(data_dir) / DEMO_PARTS_REL
    if parts.exists() and any(parts.glob("*.parquet")):
        return parts
    try:
        import duckdb  # noqa: PLC0415  可选依赖
    except ImportError:
        return None
    db_path = str((Path(data_dir) / DEMO_DB_REL).resolve()).replace("'", "''")
    parts.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    try:
        con.execute(f"ATTACH '{db_path}' AS s (TYPE SQLITE, READ_ONLY)")
        for part, cond in (("part-01.parquet", "id % 2 = 1"), ("part-02.parquet", "id % 2 = 0")):
            target = str((parts / part).resolve()).replace("'", "''")
            con.execute(
                f"COPY (SELECT * FROM s.orders WHERE {cond} ORDER BY id)"
                f" TO '{target}' (FORMAT PARQUET)"
            )
    finally:
        con.close()
    return parts


def seed_demo_workspace(analysis, data_dir: str | Path) -> bool:
    """播种示例分析工作区（`data/analysis/demo.duckdb`）：一张宽表 + 一个指向分片的视图。

    切到「⚗ demo · 分析工作区」就能右键「数据画像（SUMMARIZE）」、导出 Parquet，
    不用先自己导数据。已存在同名工作区则不动。
    """
    if analysis is None:
        return False
    try:
        import duckdb  # noqa: PLC0415  可选依赖
    except ImportError:
        return False
    target = Path(analysis.root) / f"{DEMO_WS}.duckdb"
    if target.exists():
        return False
    db_path = str((Path(data_dir) / DEMO_DB_REL).resolve()).replace("'", "''")
    parts_glob = str((Path(data_dir) / DEMO_PARTS_REL / "*.parquet").resolve()).replace("'", "''")
    target.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(target))
    try:
        con.execute(f"ATTACH '{db_path}' AS s (TYPE SQLITE, READ_ONLY)")
        con.execute(
            """
            CREATE TABLE sales_daily AS
            SELECT CAST(created_at AS TIMESTAMP)::DATE AS day,
                   channel,
                   count(*) AS orders_n,
                   round(sum(amount), 2) AS revenue,
                   round(avg(amount), 2) AS avg_amount,
                   max(amount) FILTER (WHERE status = 'refunded') AS refunded_max
            FROM s.orders
            GROUP BY 1, 2
            ORDER BY 1, 2
            """
        )
        con.execute("DETACH s")
        if (Path(data_dir) / DEMO_PARTS_REL).exists():
            con.execute(f"CREATE VIEW orders_all AS SELECT * FROM read_parquet('{parts_glob}')")
    finally:
        con.close()
    return True


def example_graph(orders_path: str, users_path: str, csv_path: str) -> dict:
    return {
        "nodes": [
            {"id": "n_src_orders", "type": "file", "name": "orders", "x": 30, "y": 40,
             "cfg": {"path": orders_path}},
            {"id": "n_src_users", "type": "file", "name": "users", "x": 30, "y": 150,
             "cfg": {"path": users_path}},
            {"id": "n_cost", "type": "file", "name": "channel_cost", "x": 30, "y": 260,
             "cfg": {"path": csv_path}},
            {"id": "n_paid", "type": "filter", "name": "paid_orders", "x": 260, "y": 40,
             "cfg": {"where": "status = 'paid'"}},
            {"id": "n_join", "type": "join", "name": "orders_with_user", "x": 490, "y": 90,
             "cfg": {"kind": "INNER", "on": "l.uid = r.id",
                     "select": "l.*, r.name AS user_name, r.active"}},
            {"id": "n_agg", "type": "aggregate", "name": "by_channel", "x": 720, "y": 90,
             "cfg": {"group": "channel",
                     "aggs": "count(*) AS orders_n, round(sum(amount), 2) AS revenue,"
                             " round(avg(amount), 2) AS avg_amount,"
                             " count(DISTINCT uid) AS buyers"}},
            {"id": "n_roi", "type": "sql", "name": "channel_roi", "x": 950, "y": 150,
             "cfg": {"sql": "SELECT b.channel, b.orders_n, b.buyers, b.revenue,"
                            " b.avg_amount, c.cost_total,"
                            " round(b.revenue / c.cost_total, 2) AS roi"
                            " FROM by_channel b JOIN channel_cost c"
                            " ON b.channel = c.channel"}},
            {"id": "n_out", "type": "output", "name": "report", "x": 1180, "y": 150,
             "cfg": {"order_by": "roi DESC", "limit": 100}},
        ],
        "edges": [
            {"from": "n_src_orders", "to": "n_paid", "port": "in"},
            {"from": "n_paid", "to": "n_join", "port": "left"},
            {"from": "n_src_users", "to": "n_join", "port": "right"},
            {"from": "n_join", "to": "n_agg", "port": "in"},
            {"from": "n_agg", "to": "n_roi", "port": "in"},
            {"from": "n_cost", "to": "n_roi", "port": "in2"},  # 仅表意+定序（SQL 节点按名引用）
            {"from": "n_roi", "to": "n_out", "port": "in"},
        ],
    }


def timeseries_graph(orders_path: str) -> dict:
    """时序分桶 + 窗口累计：订单按天/渠道汇总后，算每个渠道的累计收入。"""
    return {
        "nodes": [
            {"id": "n_src", "type": "file", "name": "orders", "x": 30, "y": 40,
             "cfg": {"path": orders_path}},
            # 源库的 created_at 是文本，date_trunc 需要 TIMESTAMP；用 SQL 节点转一次类型
            {"id": "n_ts", "type": "sql", "name": "orders_ts", "x": 260, "y": 40,
             "cfg": {"sql": "SELECT id, channel, amount,"
                            " CAST(created_at AS TIMESTAMP) AS ts FROM orders"}},
            {"id": "n_daily", "type": "timeseries", "name": "daily", "x": 490, "y": 40,
             "cfg": {"time_col": "ts", "grain": "day", "group": "channel",
                     "aggs": "count(*) AS orders_n, round(sum(amount), 2) AS revenue"}},
            {"id": "n_win", "type": "window", "name": "running", "x": 720, "y": 40,
             "cfg": {"partition": "channel", "order_by": "ts",
                     "exprs": "sum(revenue) AS cum_revenue"}},
            {"id": "n_out", "type": "output", "name": "trend", "x": 950, "y": 40,
             "cfg": {"order_by": "ts, channel", "limit": 500, "view": "chart",
                     "chart": {"type": "line", "x": "ts", "y": "revenue", "agg": "sum"}}},
        ],
        "edges": [
            {"from": "n_src", "to": "n_ts", "port": "in"},
            {"from": "n_ts", "to": "n_daily", "port": "in"},
            {"from": "n_daily", "to": "n_win", "port": "in"},
            {"from": "n_win", "to": "n_out", "port": "in"},
        ],
    }


def asof_graph(trades_path: str, quotes_path: str) -> dict:
    """ASOF JOIN：每笔成交匹配成交时刻之前最近的一条报价。

    节点内 SQL 别名固定为 a（输入 1，事实表）与 b（输入 2，参照表）；
    ON 的最后一个条件是范围比较（a 的时间 >= b 的时间），这是 DuckDB ASOF 的语法要求。
    """
    return {
        "nodes": [
            {"id": "n_trades", "type": "file", "name": "trades", "x": 30, "y": 40,
             "cfg": {"path": trades_path}},
            {"id": "n_quotes", "type": "file", "name": "quotes", "x": 30, "y": 160,
             "cfg": {"path": quotes_path}},
            {"id": "n_asof", "type": "asof_join", "name": "trade_with_quote", "x": 300, "y": 90,
             "cfg": {"kind": "LEFT",
                     "on": "a.sym = b.sym AND CAST(a.ts AS TIMESTAMP) >= CAST(b.ts AS TIMESTAMP)",
                     "select": "a.sym, a.ts AS trade_ts, a.qty, a.px AS trade_px,"
                               " b.price AS quote_px, b.ts AS quote_ts"}},
            {"id": "n_out", "type": "output", "name": "matched", "x": 560, "y": 90,
             "cfg": {"order_by": "trade_ts, sym", "limit": 200}},
        ],
        "edges": [
            {"from": "n_trades", "to": "n_asof", "port": "in_1"},
            {"from": "n_quotes", "to": "n_asof", "port": "in_2"},
            {"from": "n_asof", "to": "n_out", "port": "in"},
        ],
    }


def profile_graph(parts_path: str) -> dict:
    """一个文件源（目录）分三路：质量画像、宽表逆透视、抽样。

    文件节点指向 `demo/parts/` 目录：两个分片被当作一张视图读，说明多文件导入的用法。
    """
    return {
        "nodes": [
            {"id": "n_parts", "type": "file", "name": "orders_parts", "x": 30, "y": 160,
             "cfg": {"path": parts_path}},
            {"id": "n_q", "type": "quality", "name": "quality", "x": 280, "y": 40,
             "cfg": {"cols": "id, uid, channel, amount, status, created_at"}},
            {"id": "n_q_out", "type": "output", "name": "quality_report", "x": 520, "y": 40,
             "cfg": {"order_by": "column_name", "limit": 100}},
            {"id": "n_agg", "type": "aggregate", "name": "by_channel", "x": 280, "y": 160,
             "cfg": {"group": "channel",
                     "aggs": "count(*) AS orders_n, round(sum(amount), 2) AS revenue,"
                             " round(avg(amount), 2) AS avg_amount"}},
            {"id": "n_unp", "type": "unpivot", "name": "metrics_long", "x": 520, "y": 160,
             "cfg": {"cols": "orders_n, revenue, avg_amount",
                     "name_col": "metric", "value_col": "value"}},
            {"id": "n_unp_out", "type": "output", "name": "metrics_report", "x": 760, "y": 160,
             "cfg": {"order_by": "channel, metric", "limit": 100}},
            {"id": "n_smp", "type": "sample", "name": "sample_20pct", "x": 280, "y": 280,
             "cfg": {"mode": "percent", "value": 20, "method": "bernoulli"}},
            {"id": "n_smp_out", "type": "output", "name": "sample_report", "x": 520, "y": 280,
             "cfg": {"order_by": "id", "limit": 100}},
        ],
        "edges": [
            {"from": "n_parts", "to": "n_q", "port": "in"},
            {"from": "n_q", "to": "n_q_out", "port": "in"},
            {"from": "n_parts", "to": "n_agg", "port": "in"},
            {"from": "n_agg", "to": "n_unp", "port": "in"},
            {"from": "n_unp", "to": "n_unp_out", "port": "in"},
            {"from": "n_parts", "to": "n_smp", "port": "in"},
            {"from": "n_smp", "to": "n_smp_out", "port": "in"},
        ],
    }


def funnel_graph(events_path: str) -> dict:
    """渠道漏斗：访问 → 加购 → 下单 → 支付，算每一步的人数与相对上一步的转化率。

    window 节点里 `first_value(users)` 取的是第一步（访问）人数——窗口按 ord 排序，
    第一行就是访问层，比再套一层子查询更直接。
    """
    return {
        "nodes": [
            {"id": "n_ev", "type": "file", "name": "events", "x": 30, "y": 60,
             "cfg": {"path": events_path}},
            {"id": "n_steps", "type": "sql", "name": "funnel_users", "x": 260, "y": 60,
             "cfg": {"sql": "SELECT step, count(DISTINCT uid) AS users,"
                            " CASE step WHEN 'visit' THEN 1 WHEN 'add_cart' THEN 2"
                            " WHEN 'order' THEN 3 WHEN 'pay' THEN 4 ELSE 9 END AS ord"
                            " FROM events GROUP BY step"}},
            {"id": "n_win", "type": "window", "name": "with_prev", "x": 490, "y": 60,
             "cfg": {"order_by": "ord",
                     "exprs": "first_value(users) AS visit_users\nlag(users) AS prev_users"}},
            {"id": "n_rate", "type": "sql", "name": "funnel_rate", "x": 720, "y": 60,
             "cfg": {"sql": "SELECT step, users, visit_users, prev_users,"
                            " round(users * 100.0 / NULLIF(visit_users, 0), 1) AS pct_of_visit,"
                            " round(users * 100.0 / NULLIF(prev_users, 0), 1) AS step_rate"
                            " FROM with_prev ORDER BY ord"}},
            {"id": "n_out", "type": "output", "name": "funnel", "x": 950, "y": 60,
             "cfg": {"order_by": "", "limit": 100, "view": "chart",
                     "chart": {"type": "funnel", "x": "step", "y": "users", "agg": ""}}},
        ],
        "edges": [
            {"from": "n_ev", "to": "n_steps", "port": "in"},
            {"from": "n_steps", "to": "n_win", "port": "in"},
            {"from": "n_win", "to": "n_rate", "port": "in"},
            {"from": "n_rate", "to": "n_out", "port": "in"},
        ],
    }


def rfm_graph(orders_path: str) -> dict:
    """用户分层（RFM）：把「最近一次购买 / 购买次数 / 累计金额」折算成分层标签。

    分档放在子查询外层，因为同一层 SELECT 里不能引用刚算出的别名（recency_days）。
    """
    return {
        "nodes": [
            {"id": "n_orders", "type": "file", "name": "orders", "x": 30, "y": 60,
             "cfg": {"path": orders_path}},
            {"id": "n_paid", "type": "filter", "name": "paid_orders", "x": 260, "y": 60,
             "cfg": {"where": "status = 'paid'"}},
            {"id": "n_base", "type": "sql", "name": "rfm_base", "x": 490, "y": 60,
             "cfg": {"sql": "SELECT uid, max(CAST(created_at AS TIMESTAMP)) AS last_buy,"
                            " count(*) AS freq, round(sum(amount), 2) AS monetary"
                            " FROM paid_orders GROUP BY uid"}},
            {"id": "n_score", "type": "sql", "name": "rfm_score", "x": 720, "y": 60,
             "cfg": {"sql": "SELECT uid, freq, monetary, last_buy, recency_days,"
                            " CASE WHEN freq >= 7 AND monetary >= 2500 THEN '高价值'"
                            "      WHEN freq >= 5 THEN '成长'"
                            "      WHEN recency_days >= 15 THEN '流失风险'"
                            "      ELSE '一般' END AS segment"
                            " FROM (SELECT uid, freq, monetary, last_buy,"
                            "   date_diff('day', last_buy,"
                            "     (SELECT max(last_buy) FROM rfm_base)) AS recency_days"
                            "   FROM rfm_base)"}},
            {"id": "n_agg", "type": "aggregate", "name": "by_segment", "x": 950, "y": 60,
             "cfg": {"group": "segment",
                     "aggs": "count(*) AS users, round(sum(monetary), 2) AS revenue,"
                             " round(avg(freq), 1) AS avg_orders"}},
            {"id": "n_win", "type": "window", "name": "segment_total", "x": 1180, "y": 60,
             "cfg": {"exprs": "sum(users) AS total_users"}},
            {"id": "n_pct", "type": "sql", "name": "segment_share", "x": 1410, "y": 60,
             "cfg": {"sql": "SELECT segment, users, revenue, avg_orders, total_users,"
                            " round(users * 100.0 / total_users, 1) AS user_pct"
                            " FROM segment_total ORDER BY revenue DESC"}},
            {"id": "n_out", "type": "output", "name": "segments", "x": 1640, "y": 60,
             "cfg": {"order_by": "", "limit": 100, "view": "chart",
                     "chart": {"type": "bar", "x": "segment", "y": "users", "agg": ""}}},
        ],
        "edges": [
            {"from": "n_orders", "to": "n_paid", "port": "in"},
            {"from": "n_paid", "to": "n_base", "port": "in"},
            {"from": "n_base", "to": "n_score", "port": "in"},
            {"from": "n_score", "to": "n_agg", "port": "in"},
            {"from": "n_agg", "to": "n_win", "port": "in"},
            {"from": "n_win", "to": "n_pct", "port": "in"},
            {"from": "n_pct", "to": "n_out", "port": "in"},
        ],
    }


def dod_graph(orders_path: str) -> dict:
    """日销售波动预警：按天汇总后和前一天比，波动超过 100%（翻倍或腰斩）的日子单独列出来。"""
    return {
        "nodes": [
            {"id": "n_orders", "type": "file", "name": "orders", "x": 30, "y": 60,
             "cfg": {"path": orders_path}},
            {"id": "n_ts", "type": "sql", "name": "paid_orders", "x": 260, "y": 60,
             "cfg": {"sql": "SELECT CAST(created_at AS TIMESTAMP) AS ts, amount"
                            " FROM orders WHERE status = 'paid'"}},
            {"id": "n_daily", "type": "timeseries", "name": "daily", "x": 490, "y": 60,
             "cfg": {"time_col": "ts", "grain": "day",
                     "aggs": "count(*) AS orders_n, round(sum(amount), 2) AS revenue"}},
            {"id": "n_prev", "type": "window", "name": "with_prev", "x": 720, "y": 60,
             "cfg": {"order_by": "ts", "exprs": "lag(revenue) AS prev_revenue"}},
            {"id": "n_delta", "type": "sql", "name": "dod_delta", "x": 950, "y": 60,
             "cfg": {"sql": "SELECT ts, orders_n, revenue, prev_revenue,"
                            " round((revenue - prev_revenue) * 100.0"
                            "       / NULLIF(prev_revenue, 0), 1) AS dod_pct"
                            " FROM with_prev WHERE prev_revenue IS NOT NULL"}},
            {"id": "n_alert", "type": "filter", "name": "big_swings", "x": 1180, "y": 60,
             "cfg": {"where": "abs(dod_pct) >= 100"}},
            {"id": "n_out", "type": "output", "name": "alerts", "x": 1410, "y": 60,
             "cfg": {"order_by": "ts", "limit": 100}},
            {"id": "n_trend", "type": "output", "name": "daily_trend", "x": 1180, "y": 220,
             "cfg": {"order_by": "ts", "limit": 100, "view": "chart",
                     "chart": {"type": "line", "x": "ts", "y": "revenue", "agg": ""}}},
        ],
        "edges": [
            {"from": "n_orders", "to": "n_ts", "port": "in"},
            {"from": "n_ts", "to": "n_daily", "port": "in"},
            {"from": "n_daily", "to": "n_prev", "port": "in"},
            {"from": "n_prev", "to": "n_delta", "port": "in"},
            {"from": "n_delta", "to": "n_alert", "port": "in"},
            {"from": "n_alert", "to": "n_out", "port": "in"},
            {"from": "n_delta", "to": "n_trend", "port": "in"},
        ],
    }


def _chart_of(graph: dict | None) -> dict | None:
    """示例输出节点上的图表配置（新版示例把图表挂在 output 节点上）。"""
    for n in (graph or {}).get("nodes") or []:
        chart = (n.get("cfg") or {}).get("chart")
        if chart:
            return chart
    return None


def _is_old_template(graph: dict | None) -> bool:
    """旧版示例的特征：有「取数」节点（依赖数据库连接）。新版一律用文件节点读预装 CSV。"""
    return any(n.get("type") == "source" for n in (graph or {}).get("nodes") or [])


def seed_examples(workflows, data_dir: str | Path, analysis=None) -> bool:
    """首次启动播种：示例库 / CSV / 分片 / 示例工作区缺了就生成；workflow 表为空时写入示例流程。

    返回是否安装了示例流程（库里已有任意一条示例时跳过）。数据文件与工作区
    独立于流程始终补齐：已装实例升级后即便不补流程，文件也已经就位。
    """
    seed_demo_db(data_dir)
    files = seed_demo_files(data_dir)
    parts = seed_demo_parts(data_dir)
    seed_demo_workspace(analysis, data_dir)

    # 何时安装/覆盖：库里一条示例都没有（全新安装或升级），或示例还是旧模板
    # （取数节点依赖某个连接，换台机器就报「项目不存在」）。已是新版的示例不覆盖，
    # 用户删掉的个别示例也不会复活——示例是可删的引导材料。
    plans: list[tuple[str, dict, dict | None]] = [
        (EXAMPLE_NAME,
         example_graph(str(files["orders"]), str(files["customers"]), str(files["cost"])),
         EXAMPLE_CHART),
        (TS_EXAMPLE_NAME, timeseries_graph(str(files["orders"])), TREND_CHART),
        (ASOF_EXAMPLE_NAME, asof_graph(str(files["trades"]), str(files["quotes"])), None),
        (FUNNEL_EXAMPLE_NAME, funnel_graph(str(files["events"])), None),
        (RFM_EXAMPLE_NAME, rfm_graph(str(files["orders"])), None),
        (DOD_EXAMPLE_NAME, dod_graph(str(files["orders"])), None),
    ]
    # 分片目录没生成（DuckDB 未安装）就不写依赖它的示例，免得新用户点开就跑挂
    if parts is not None:
        plans.append((PROFILE_EXAMPLE_NAME, profile_graph(str(parts)), None))

    existing = {w.name for w in workflows.list()}
    desired = {name: graph for name, graph, _ in plans}
    stale = set()
    for name in existing & set(desired):
        old = workflows.get(name).graph
        # 旧模板（依赖连接），或图表配置与新版不一致（例如示例里图表没挂到输出节点上）
        if _is_old_template(old) or _chart_of(old) != _chart_of(desired[name]):
            stale.add(name)
    missing = set(LATE_EXAMPLE_NAMES) - existing        # 后加的示例，老库升级时补上
    if existing & set(EXAMPLE_NAMES) and not stale and not missing:
        return False
    fresh = not (existing & set(EXAMPLE_NAMES))         # 一条示例都没有：全新安装
    from .workflows import compile_graph
    for name, graph, chart in plans:
        if not fresh and name in existing and name not in stale:
            continue  # 不动用户已有的示例，也不复活用户删掉的早期示例
        sources = compile_graph(graph)["sources"]  # 顺带校验模板本身合法
        workflows.save(name, EXAMPLE_WORKSPACE, "", sources, chart=chart, graph=graph)
    return True
