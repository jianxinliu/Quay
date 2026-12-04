"""连接管理与 SSH 配置的保存 / 删除 / 测试。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ..drivers import (
    UnsupportedEngineError,
    connectable_engines,
    engine_default_port,
    get_driver,
)

if TYPE_CHECKING:

    from ..service import DbmService

from .common import _ENV_COLOR, _env_badge, _esc, _page, _set_row, _set_section
from .context import AdminContext

# redis 有独立适配器（redis_engine.py，不走 SQLAlchemy），不在驱动注册表里；
# 把它单列出来，是因为连接表单/默认端口/图标仍然要用到它。
_NON_DRIVER_ENGINES = ("redis",)


def _connectable_engines() -> tuple[str, ...]:
    """连接表单下拉的引擎清单 = 已注册且可连接的驱动 + 独立适配器（redis）。

    新增一种可连数据库时这里自动出现——只需在 drivers/ 加驱动并注册。
    """
    return tuple(connectable_engines()) + _NON_DRIVER_ENGINES


# 非注册表引擎的图标（redis）；驱动自带的图标见各驱动的 icon 属性
_EXTRA_ENGINE_ICONS = {"redis": "redis"}

# 引擎 → 连接表单的默认端口（空串 = 不预填）。来自驱动的 default_port；redis 单列。
def _engine_default_ports() -> dict[str, str]:
    out: dict[str, str] = {}
    for e in _connectable_engines():
        # redis 等非注册表引擎没有驱动，端口单列在下面
        port = engine_default_port(e)
        out[e] = str(port) if port else ""
    out["redis"] = "6379"
    return out


# 「看起来仍是自动填的」端口集合：用户没定制时才允许引擎切换覆盖它。
# 表单每次渲染都现算——晚注册的驱动（如测试替身）也能进下拉。
def _default_ports_js() -> str:
    return "{" + ",".join(f"{e}:'{v}'" for e, v in _engine_default_ports().items()) + "}"


def _auto_ports_js() -> str:
    return json.dumps(sorted({""} | set(_engine_default_ports().values())))


def _engine_icon_file(engine: str) -> str | None:
    """品牌 logo 文件名（devicon，vendored 到 static/db-icons/）；没有就 None。"""
    try:
        f = get_driver(engine).icon
    except UnsupportedEngineError:
        f = None
    return f or _EXTRA_ENGINE_ICONS.get(engine)


def _engine_icon(engine: str) -> str:
    """连接列表里引擎名前的品牌 logo（无对应图标则空串）。文件名来自驱动的 icon 属性。"""
    f = _engine_icon_file(engine)
    if not f:
        return ""
    return (f"<img src='/admin/static/db-icons/{f}.svg' alt='' title='{_esc(engine)}' "
            f"style='width:15px;height:15px;vertical-align:middle;margin-right:6px'>")


def _keyring_available() -> bool:
    try:
        import keyring  # noqa: PLC0415, F401
        return True
    except ImportError:
        return False


def _field(label: str, name: str, value: object = "", *, ph: str = "", typ: str = "text",
           width: str = "260px") -> str:
    return (f"<label>{_esc(label)}</label>"
            f"<input type='{typ}' name='{name}' value='{_esc(value)}' placeholder='{_esc(ph)}' "
            f"style='width:{width}'>")


def _ident_select(selected: str, identities: list[str]) -> str:
    """跳板行里的证书下拉：空值＝内联填写，其余为 SSH 配置库里的名字。"""
    opts = [f"<option value=''{'' if selected else ' selected'}>不引用，就地填写</option>"]
    for n in identities:
        opts.append(f"<option value='{_esc(n)}'{' selected' if n == selected else ''}>{_esc(n)}</option>")
    return f"<select name='hop_identity' class='hop-ident'>{''.join(opts)}</select>"


def _key_select(name: str, selected: str, keys: list[str], legacy_path: str = "",
                cls: str = "", empty_label: str = "不指定") -> str:
    """私钥下拉：选项是私钥库里的名字。

    legacy_path 是旧配置里直接写的路径：作为一个单独选项保留并默认选中，
    原样保存不丢，用户改选私钥库里的某一把时才被替换。
    """
    opts = [f"<option value=''{'' if (selected or legacy_path) else ' selected'}>"
            f"{_esc(empty_label)}</option>"]
    if legacy_path:
        opts.append(f"<option value='{_LEGACY_KEY}'{'' if selected else ' selected'}>"
                    f"路径 {_esc(legacy_path)}</option>")
    for n in keys:
        opts.append(f"<option value='{_esc(n)}'{' selected' if n == selected else ''}>{_esc(n)}</option>")
    return (f"<select name='{name}' class='{cls}' aria-label='私钥'>{''.join(opts)}"
            f"<option value='{_NEW_KEY}'>＋ 新增私钥…</option></select>")


# 私钥下拉里的两个特殊值：保留旧路径 / 就地新增一把（选它时前端弹出新增条，不会被提交）
_LEGACY_KEY = "__path__"
_NEW_KEY = "__new__"


def _hop_row(hop, identities: list[str], keys: list[str] | None = None) -> str:  # noqa: ANN001
    """一跳占一行：序号 / SSH 配置 / host / user / port / 私钥 / 删除。

    SSH 配置放在最前：引用配置时后面三项都可留空继承，顺序反过来用户会先填一遍
    再发现白填了。列名由跳板区顶部的列头统一给出；跳号由前端按 DOM 顺序重排。
    """
    host = _esc(hop.host) if hop else ""
    user = _esc(hop.user or "") if hop else ""
    port = _esc(hop.port or "") if hop else ""
    identity = (hop.identity or "") if hop else ""
    keyp = (hop.key_path or "") if hop else ""
    key = (hop.key or "") if hop else ""
    return (
        "<div class='hop-row'>"
        "<span class='hop-no'>1</span>"
        f"{_ident_select(identity, identities)}"
        f"<input name='hop_host' value='{host}' placeholder='主机' aria-label='主机'>"
        f"<input name='hop_user' value='{user}' placeholder='用户' aria-label='用户'>"
        f"<input name='hop_port' value='{port}' placeholder='22' aria-label='端口'>"
        f"{_key_select('hop_key', key, keys or [], legacy_path='' if key else keyp, cls='hop-key')}"
        f"<input type='hidden' name='hop_key_path' value='{_esc(keyp)}'>"
        "<button type='button' class='hop-del' title='删除这一跳'>✕</button>"
        "</div>"
    )


def _parse_hop_rows(f) -> list[dict]:  # noqa: ANN001
    """从表单的平行数组字段还原跳板列表。

    一行保留的条件：填了 host **或** 引用了一条 SSH 配置（identity）——仅引用配置时
    host/user/port 可留空，由配置继承。两者都空的行才跳过。私钥 hop_key 是私钥库名字；
    取特殊值时用同一行隐藏的 hop_key_path（旧配置里的路径）。
    """
    hosts = f.getlist("hop_host")
    users = f.getlist("hop_user")
    ports = f.getlist("hop_port")
    idents = f.getlist("hop_identity")
    key_paths = f.getlist("hop_key_path")
    keys = f.getlist("hop_key")

    def _at(seq, i):  # noqa: ANN001
        return str(seq[i]).strip() if i < len(seq) else ""

    out: list[dict] = []
    n = max(len(hosts), len(idents))
    for i in range(n):
        host = _at(hosts, i)
        identity = _at(idents, i)
        if not host and not identity:
            continue
        hop: dict = {}
        if host:
            hop["host"] = host
        if _at(users, i):
            hop["user"] = _at(users, i)
        if _at(ports, i):
            hop["port"] = int(_at(ports, i))
        if identity:
            hop["identity"] = identity
        key = _at(keys, i)
        if not keys:
            # 请求里根本没有 hop_key（老页面或脚本直接 POST）：按旧规则用内联路径
            if not identity and _at(key_paths, i):
                hop["key_path"] = _at(key_paths, i)
        elif key == _LEGACY_KEY:
            # 旧配置里直接写的路径，用户没改选就原样保留
            if _at(key_paths, i):
                hop["key_path"] = _at(key_paths, i)
        elif key and key != _NEW_KEY:
            hop["key"] = key
        out.append(hop)
    return out


def _connection_form(project: str, connection: str, cfg, identities: list[str],  # noqa: ANN001
                     keys: list[str] | None = None) -> str:
    """连接增删改表单。编辑时锁定 project/connection，密码留空表示不改。

    按「身份 → 连到哪 → 用什么账号 → 怎么到达 → 取多少/给 agent 看多少」分区，
    与系统设置同一套账本行。**每个 `cf-*` 类名都是前端按引擎显隐整行的钩子**
    （sqlite 不要账号与跳板、redis 不要 user 与 writer），改结构时不能丢。
    """
    is_edit = cfg is not None
    ro = "readonly" if is_edit else ""
    engines_opts = "".join(
        f"<option value='{e}'{' selected' if cfg and cfg.engine == e else ''}>{e}</option>"
        for e in _connectable_engines()
    )
    envs_opts = "".join(
        f"<option value='{e}'{' selected' if cfg and cfg.environment == e else ''}>{e}</option>"
        for e in ("local", "dev", "staging", "prod")
    )
    ssh_extra = " ".join(cfg.ssh_options) if cfg and cfg.ssh_options else ""
    keys = keys or []
    hop_rows = "".join(_hop_row(h, identities, keys) for h in (cfg.jump_hosts if cfg else []))
    empty_hop = _hop_row(None, identities, keys)
    masks = ", ".join(cfg.policy.mask_columns) if cfg else ""
    mask_mode = "" if not cfg or cfg.policy.mask_default_patterns is None else (
        "1" if cfg.policy.mask_default_patterns else "0")
    mask_opts = "".join(
        f"<option value='{v}'{' selected' if mask_mode == v else ''}>{_esc(t)}</option>"
        for v, t in (("", "跟随全局设置"), ("1", "开：自动脱敏"), ("0", "关：返回真实值")))
    pw_ph = "留空 = 不修改" if is_edit else "写入系统钥匙串"
    writer_user = cfg.writer.user if cfg and cfg.writer else ""
    is_edit_js = "true" if is_edit else "false"

    def txt(name: str, value: object = "", ph: str = "", typ: str = "text") -> str:
        return (f"<input type='{typ}' name='{name}' value='{_esc(str(value or ''))}' "
                f"placeholder='{_esc(ph)}'>")

    basic = _set_section(
        "身份", "连接在项目下按名字寻址，agent 用 <code>项目/连接名</code> 指定要连哪个库。",
        _set_row("project", "项目", "同一个业务的连接放一个项目里。",
                 txt("project", project, "local"))
        + _set_row("connection", "连接名",
                   "创建后不可改名。" if is_edit else "如 <code>orders-prod</code>，取个一眼认得出的名字。",
                   f"<input type='text' name='connection' value='{_esc(connection)}' {ro}>")
        + _set_row("engine", "引擎", "决定下面要填哪些字段。",
                   f"<select name='engine'>{engines_opts}</select>")
        + _set_row("environment", "环境",
                   "prod 会在查询台整页套红框、写操作强制审批，也不允许作为表同步的目标。",
                   f"<select name='environment'>{envs_opts}</select>"))

    where = _set_section(
        "连到哪",
        "走 SSH 跳板时这里仍填<b>数据库自己的</b>地址，隧道由下面的跳板链负责打通。",
        _set_row("host", "主机", "", txt("host", cfg.host if cfg else "", "127.0.0.1"),
                 cls="cf-hostport")
        + _set_row("port", "端口", "",
                   txt("port", cfg.port if cfg else "", "3306", "number"), cls="cf-hostport")
        + _set_row("database", "库",
                   "<span class='cf-db-mysql'>留空 = 连到实例但不绑定默认库，"
                   "查询要用「库名.表名」全限定。</span>"
                   "<span class='cf-db-sqlite'><b>必填</b>：SQLite 文件路径，"
                   "或 <code>:memory:</code>。</span>"
                   "<span class='cf-db-redis'>Redis 逻辑库编号，默认 0。</span>",
                   txt("database", cfg.database if cfg else "")))

    creds = _set_section(
        "账号",
        "两个账号是这套系统的地基：日常查询走只读账号，只有审批通过的写操作才切到 writer。",
        _set_row("user", "只读账号",
                 "<span class='cf-cred-note'>必须是<b>最小权限的只读账号</b>。"
                 "保存时会实地校验，发现它有写权限或是超级用户会被拦下。</span>"
                 "<span class='cf-redis-pw-note'>Redis 没有用户名，密码即 requirepass。</span>",
                 txt("user", cfg.user if cfg else ""), cls="cf-cred cf-cred-user")
        + _set_row("password", "只读账号密码", "", txt("password", "", pw_ph, "password"),
                   cls="cf-cred cf-cred-pw")
        + _set_row("writer_user", "writer 账号",
                   "留空 = 这条连接只能读，agent 的写操作会被直接拒绝。",
                   txt("writer_user", writer_user), cls="cf-writer")
        + _set_row("writer_password", "writer 密码", "",
                   txt("writer_password", "", pw_ph, "password"), cls="cf-writer")
        + _set_row("force_privileged", "允许高权限账号",
                   "只读账号校验不通过时，勾选它强行保存。"
                   "<b>意味着日常查询也用着一个能写的账号</b>，只在你清楚后果时用。",
                   "<label class='sw'><input type='checkbox' name='force_privileged' value='1'>"
                   "<span class='track'></span><span class='state'>关闭</span></label>"),
        guard=True)

    ssh = _set_section(
        "SSH 跳板链",
        "按顺序打通，最后一跳转发到上面的数据库地址；无跳板即直连。"
        "可引用<a href='/admin/settings?tab=ssh'>已保存的 SSH 配置和私钥</a>，主机等留空即继承。",
        f"<div class='set-row wide'><div class='ctl' style='margin-top:0'>"
        "<div id='hop-path' class='hop-diagram'></div>"
        "<div class='hop-head'><span></span><span>SSH 配置</span><span>主机</span>"
        "<span>用户</span><span>端口</span><span>私钥</span><span></span></div>"
        f"<div id='hops'>{hop_rows}</div>"
        f"<template id='hop-tpl'>{empty_hop}</template>"
        "<div id='newkey-bar' class='newkey-bar' hidden>"
        "<span class='nk-tt'>新增私钥</span>"
        "<input id='nk-name' placeholder='名字，如 work' aria-label='私钥名'>"
        "<input id='nk-path' placeholder='~/.ssh/id_ed25519' aria-label='私钥路径'>"
        "<button type='button' id='nk-save' class='btn btn-primary btn-sm'>保存</button>"
        "<button type='button' id='nk-cancel' class='btn btn-ghost btn-sm'>取消</button>"
        "<span id='nk-err' class='nk-err'></span></div>"
        "<button type='button' id='add-hop' class='btn btn-ghost btn-sm'>＋ 加一跳</button>"
        "</div></div>"
        + _set_row("ssh_options_extra", "其它 ssh 选项",
                   "空格分隔，作用于最终目标。如 <code>-o ConnectTimeout=5</code>。",
                   txt("ssh_options_extra", ssh_extra, "-o ConnectTimeout=5"), wide=True),
        cls="cf-ssh")

    policy = _set_section(
        "取多少数据",
        "这条连接上的取数上限，比系统设置里的全局值更具体。",
        _set_row("max_rows", "单次行上限",
                 "缺 LIMIT 的查询自动兜底到这个行数。",
                 txt("max_rows", cfg.policy.max_rows if cfg else 500, "500", "number"))
        + _set_row("statement_timeout_s", "读超时",
                   "只约束只读查询（SELECT）。",
                   txt("statement_timeout_s",
                       cfg.policy.statement_timeout_s if cfg else 30, "30", "number")
                   + "<span class='unit'>秒</span>", cls="cf-timeouts")
        + _set_row("write_timeout_s", "写超时",
                   "给 writer 账号的大 DELETE/UPDATE 留足时间，避免 socket 提前断开报 2013。"
                   "跑飞的写可以在查询台点「取消」直接 KILL。",
                   txt("write_timeout_s",
                       cfg.policy.write_timeout_s if cfg else 600, "600", "number")
                   + "<span class='unit'>秒</span>", cls="cf-timeouts"))

    mask = _set_section(
        "给 agent 看多少",
        "只影响 agent 的 query / sample_rows。你在查询台和导出里看到的一直是真实值。",
        _set_row("mask_columns", "脱敏列",
                 "逗号分隔，点名的列<b>始终</b>脱敏，不受下面的开关影响。",
                 txt("mask_columns", masks, "email, phone"))
        + _set_row("mask_default_patterns", "敏感列自动脱敏",
                   "按内置词表（password / token / secret / id_card…）猜哪些列敏感。"
                   "默认跟随系统设置里的全局开关，这里可以为这条连接单独定。",
                   f"<select name='mask_default_patterns'>{mask_opts}</select>"),
        guard=True)

    return f"""<div id="conn-err" class="errbar" style="display:none"></div>
<form id="conn-form" method="post" action="/admin/connections/save">
{basic}{where}{creds}{ssh}{policy}{mask}
 <div class="conn-actions">
  <div id="conn-test-result" class="test-pop" role="status" aria-live="polite" hidden></div>
  <button class="btn btn-ghost" type="button" id="btn-test">测试连接</button>
  <button class="btn btn-ghost" type="button" id="btn-test-ssh">测试 SSH 隧道</button>
  <span class="spacer"></span>
  {"<a class='btn btn-ghost' href='/admin/settings?tab=connections'>取消</a>" if is_edit else ""}
  <button class="btn btn-primary" type="submit">{'保存修改' if is_edit else '创建连接'}</button>
 </div>
</form>
<script>
(function(){{
  var form = document.getElementById('conn-form');
  var err = document.getElementById('conn-err');
  if (!form) return;

  // SSH 跳板：每跳一行，引用 SSH 配置时主机/用户/端口留空即继承（占位符显示「继承」），可增删；
  // 顶部路径条把整条链（本机 → 各跳 → 数据库）连成一句话，一眼看出流量怎么走。
  var hops = document.getElementById('hops');
  var hopTpl = document.getElementById('hop-tpl');
  var hopPath = document.getElementById('hop-path');
  function esc(t){{ return String(t).replace(/[&<>"']/g, function(c){{
    return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]; }}); }}
  // 示意图：本机 →(SSH)→ 跳板… →(转发)→ 数据库。数据库地址是「从最后一跳看过去」的，
  // 填 127.0.0.1 指的是跳板机自己——这是最常见的误解，所以在数据库节点下直接写明。
  var ICON = {{
    me: '<svg viewBox="0 0 24 24"><rect x="4" y="5" width="16" height="11" rx="1.5"/><path d="M2 19h20"/></svg>',
    hop: '<svg viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="7" rx="1.5"/><rect x="4" y="13" width="16" height="7" rx="1.5"/><path d="M8 7.5h.01M8 16.5h.01"/></svg>',
    db: '<svg viewBox="0 0 24 24"><ellipse cx="12" cy="6" rx="7" ry="2.5"/><path d="M5 6v12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5V6M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5"/></svg>'
  }};
  function node(kind, role, addr, sub){{
    return '<div class="hd-node hd-' + kind + '"><span class="hd-ic">' + ICON[kind] + '</span>'
      + '<span class="hd-role">' + role + '</span>'
      + '<span class="hd-addr" title="' + esc(addr) + '">' + esc(addr) + '</span>'
      + (sub ? '<span class="hd-sub">' + sub + '</span>' : '') + '</div>';
  }}
  function link(label){{ return '<div class="hd-link"><span>' + label + '</span></div>'; }}
  function renderHops(){{
    if (!hops) return;
    var rows = hops.querySelectorAll('.hop-row');
    var parts = [node('me', '本机', 'Quay', '')];
    Array.prototype.forEach.call(rows, function(row, i){{
      row.querySelector('.hop-no').textContent = i + 1;
      var h = row.querySelector('[name=hop_host]').value.trim();
      var u = row.querySelector('[name=hop_user]').value.trim();
      var id = row.querySelector('.hop-ident').value;
      var addr = h || id || '未填主机';
      var sub = u ? '用户 ' + esc(u) : (id ? '引用 SSH 配置' : '');
      parts.push(link('SSH'));
      parts.push(node('hop', '跳板 ' + (i + 1), addr, sub));
    }});
    var dbh = form.querySelector('[name=host]').value.trim();
    var dbp = form.querySelector('[name=port]').value.trim();
    parts.push(link(rows.length ? '转发' : '直连'));
    parts.push(node('db', '数据库', dbh ? dbh + (dbp ? ':' + dbp : '') : '未填地址',
      rows.length ? '从跳板 ' + rows.length + ' 访问的地址' : ''));
    hopPath.innerHTML = parts.join('');
  }}
  // 私钥下拉：选「＋ 新增私钥…」时弹出就地新增条，存进私钥库后所有下拉同步出现并选中
  var nkBar = document.getElementById('newkey-bar');
  var nkName = document.getElementById('nk-name');
  var nkPath = document.getElementById('nk-path');
  var nkErr = document.getElementById('nk-err');
  var nkTarget = null;
  function openNewKey(sel){{
    nkTarget = sel; nkErr.textContent = '';
    nkBar.hidden = false; nkName.focus();
  }}
  function closeNewKey(){{ nkBar.hidden = true; nkTarget = null; nkName.value = ''; nkPath.value = ''; }}
  function addKeyOption(sel, name){{
    var o = document.createElement('option'); o.value = name; o.textContent = name;
    sel.insertBefore(o, sel.querySelector('option[value="{_NEW_KEY}"]'));
  }}
  if (nkBar) {{
    document.getElementById('nk-cancel').addEventListener('click', closeNewKey);
    // 新增条在连接表单里面：回车默认会提交整张连接表单，这里改成保存私钥
    [nkName, nkPath].forEach(function(inp){{
      inp.addEventListener('keydown', function(e){{
        if (e.key === 'Enter') {{ e.preventDefault(); document.getElementById('nk-save').click(); }}
      }});
    }});
    document.getElementById('nk-save').addEventListener('click', async function(){{
      var fd = new FormData(); fd.append('name', nkName.value.trim()); fd.append('path', nkPath.value.trim());
      nkErr.textContent = '';
      try {{
        var resp = await fetch('/admin/ssh-keys/save', {{method:'POST', headers:{{'Accept':'application/json'}}, body:fd}});
        var d = await resp.json();
        if (!d.ok) {{ nkErr.textContent = d.error || '保存失败'; return; }}
        var sels = Array.prototype.slice.call(form.querySelectorAll('select.hop-key'))
          .concat(Array.prototype.slice.call(hopTpl.content.querySelectorAll('select.hop-key')));
        sels.forEach(function(sel){{
          if (!sel.querySelector('option[value="' + CSS.escape(d.name) + '"]')) addKeyOption(sel, d.name);
        }});
        if (nkTarget) {{ nkTarget.value = d.name; nkTarget.dataset.prev = d.name; }}
        closeNewKey();
      }} catch (ex) {{ nkErr.textContent = '请求失败：' + ex; }}
    }});
  }}
  function wireHop(row){{
    var sel = row.querySelector('.hop-ident');
    var key = row.querySelector('.hop-key');
    var inherit = [['hop_host', '主机'], ['hop_user', '用户'], ['hop_port', '22']];
    key.dataset.prev = key.value;
    key.addEventListener('change', function(){{
      if (key.value === '{_NEW_KEY}') {{ key.value = key.dataset.prev || ''; openNewKey(key); }}
      else key.dataset.prev = key.value;
    }});
    function toggle(){{
      var ref = !!sel.value;
      // 没在跳板上选私钥时：引用了配置就用配置里的；否则交给 ssh 自己找默认私钥
      key.options[0].textContent = ref ? '用配置的私钥' : '不指定';
      row.classList.toggle('is-ref', ref);
      inherit.forEach(function(p){{
        row.querySelector('[name=' + p[0] + ']').placeholder = ref ? '继承' : p[1];
      }});
      renderHops();
    }}
    sel.addEventListener('change', toggle); toggle();
    ['hop_host', 'hop_user'].forEach(function(n){{
      row.querySelector('[name=' + n + ']').addEventListener('input', renderHops);
    }});
    row.querySelector('.hop-del').addEventListener('click', function(){{ row.remove(); renderHops(); }});
  }}
  if (hops) Array.prototype.forEach.call(hops.querySelectorAll('.hop-row'), wireHop);
  ['host', 'port'].forEach(function(n){{
    var el = form.querySelector('[name=' + n + ']');
    if (el) el.addEventListener('input', renderHops);
  }});
  renderHops();
  var addHop = document.getElementById('add-hop');
  if (addHop) addHop.addEventListener('click', function(){{
    var row = hopTpl.content.firstElementChild.cloneNode(true);
    hops.appendChild(row); wireHop(row);
    row.querySelector('.hop-ident').focus();
  }});

  // 新增模式：引擎决定默认端口，local 环境默认 host 127.0.0.1（不覆盖用户手改的值）
  if (!{is_edit_js}) {{
    var DEFAULT_PORTS = {_default_ports_js()};
    var AUTO_PORTS = {_auto_ports_js()};
    var engineSel = form.querySelector('[name=engine]');
    var envSel = form.querySelector('[name=environment]');
    var hostInput = form.querySelector('[name=host]');
    var portInput = form.querySelector('[name=port]');
    function applyEngineDefault(){{
      // 仅当端口为空或仍是某个默认端口（说明用户没定制）时才跟随引擎变化
      if (AUTO_PORTS.indexOf(portInput.value) >= 0) portInput.value = DEFAULT_PORTS[engineSel.value] || '';
    }}
    function applyEnvDefault(){{
      if (envSel.value === 'local' && (hostInput.value === '' || hostInput.value === '127.0.0.1'))
        hostInput.value = '127.0.0.1';
    }}
    engineSel.addEventListener('change', applyEngineDefault);
    envSel.addEventListener('change', applyEnvDefault);
    applyEngineDefault(); applyEnvDefault();  // 初始填一次
  }}

  // 按引擎显隐字段（新增/编辑都生效）：sqlite 只要 database；redis 无 user/writer/超时。
  var engineSelV = form.querySelector('[name=engine]');
  function setShow(cls, on){{
    Array.prototype.forEach.call(form.querySelectorAll('.' + cls), function(el){{
      el.style.display = on ? '' : 'none';
    }});
  }}
  function applyEngineVisibility(){{
    var e = engineSelV.value;
    var isSqlite = e === 'sqlite', isRedis = e === 'redis', isCH = e === 'clickhouse';
    var isSql = e === 'mysql' || e === 'postgres';
    var hasUser = isSql || isCH;         // 有 user 账号的引擎（clickhouse 需要 user、可空密码）
    setShow('cf-hostport', !isSqlite);
    setShow('cf-cred', !isSqlite);       // sqlite 无账号
    setShow('cf-cred-user', hasUser);    // redis 无 user（密码即 requirepass）
    setShow('cf-cred-pw', !isSqlite);
    setShow('cf-cred-note', hasUser);
    setShow('cf-redis-pw-note', isRedis);
    setShow('cf-writer', isSql);         // 双账号仅 mysql/pg（clickhouse 本期只读，无 writer）
    setShow('cf-ssh', !isSqlite);        // sqlite 本地文件无需隧道
    setShow('cf-timeouts', hasUser);
    setShow('cf-db-mysql', hasUser);     // clickhouse 也用「库名」文本字段（默认 default 库）
    setShow('cf-db-sqlite', isSqlite);
    setShow('cf-db-redis', isRedis);
  }}
  engineSelV.addEventListener('change', applyEngineVisibility);
  applyEngineVisibility();

  // 测试按钮：用当前表单值探测，不保存。结果弹在操作条正上方——操作条钉在底部，
  // 弹层跟着它走，不管表单滚到哪都在视线里，不用再往上翻找结果框。
  // 结果都会自动收起，失败的报错长、停得最久；鼠标停在弹层上时暂停计时，移开后重新计。
  var resultBox = document.getElementById('conn-test-result');
  var popTimer = null, popKind = '', popHover = false;
  var POP_MS = {{ok: 5000, warn: 8000, bad: 10000}};
  function armHide(){{
    clearTimeout(popTimer);
    // 测试中鼠标就停在弹层上时，结果回来也先不计时，等移开再算
    if (POP_MS[popKind] && !popHover) popTimer = setTimeout(hideResult, POP_MS[popKind]);
  }}
  // 弹层在鼠标底下被收起时浏览器不一定补发 mouseleave，悬停标记在这里一并清掉
  function hideResult(){{ resultBox.hidden = true; popHover = false; clearTimeout(popTimer); }}
  function showResult(kind, title, detail){{
    clearTimeout(popTimer);
    var icon = {{ok: '✓', bad: '✕', warn: '!', busy: ''}}[kind];
    resultBox.className = 'test-pop ' + kind;
    resultBox.innerHTML =
      '<span class="tp-icon">' + (kind === 'busy' ? '<i class="tp-spin"></i>' : icon) + '</span>'
      + '<div class="tp-body"><div class="tp-title">' + title + '</div>'
      + (detail ? '<div class="tp-detail">' + detail + '</div>' : '') + '</div>'
      + (kind === 'busy' ? '' : '<button type="button" class="tp-close" title="关闭">✕</button>');
    resultBox.hidden = false;
    var c = resultBox.querySelector('.tp-close');
    if (c) c.addEventListener('click', hideResult);
    popKind = kind; armHide();
  }}
  resultBox.addEventListener('mouseenter', function(){{ popHover = true; clearTimeout(popTimer); }});
  resultBox.addEventListener('mouseleave', function(){{ popHover = false; if (!resultBox.hidden) armHide(); }});
  document.addEventListener('keydown', function(e){{
    if (e.key === 'Escape' && !resultBox.hidden) {{ hideResult(); e.stopPropagation(); }}
  }}, true);
  async function runTest(url, btn, label){{
    btn.disabled = true; var old = btn.textContent; btn.textContent = '测试中…';
    showResult('busy', label + '中…', '');
    try {{
      var resp = await fetch(url, {{method:'POST', headers:{{'Accept':'application/json'}}, body:new FormData(form)}});
      var d = await resp.json();
      // 连得上但账号权限过高：不算失败，用警告色提醒
      var kind = !d.ok ? 'bad' : (d.privileged ? 'warn' : 'ok');
      showResult(kind, esc(d.message || (d.ok ? '成功' : '失败')),
                 esc(d.detail || '').split(' · ').join('<br>'));
    }} catch (ex) {{ showResult('bad', '请求失败', esc(String(ex))); }}
    finally {{ btn.disabled = false; btn.textContent = old; }}
  }}
  var bt = document.getElementById('btn-test');
  var bs = document.getElementById('btn-test-ssh');
  if (bt) bt.addEventListener('click', function(){{ runTest('/admin/connections/test', bt, '测试连接'); }});
  if (bs) bs.addEventListener('click', function(){{ runTest('/admin/connections/test-ssh', bs, '测试 SSH 隧道'); }});

  form.addEventListener('submit', async function(e){{
    e.preventDefault();
    err.style.display = 'none';
    var btn = form.querySelector('button[type=submit]');
    btn.disabled = true; btn.style.opacity = '.6';
    try {{
      var resp = await fetch('/admin/connections/save', {{
        method: 'POST',
        headers: {{'Accept': 'application/json'}},
        body: new FormData(form)
      }});
      var data = await resp.json();
      if (data.ok) {{ window.location = '/admin/settings?tab=connections'; return; }}
      err.textContent = '⚠ ' + (data.error || '保存失败');
      err.style.display = 'block';
      err.scrollIntoView({{behavior: 'smooth', block: 'center'}});
    }} catch (ex) {{
      err.textContent = '⚠ 请求失败：' + ex;
      err.style.display = 'block';
    }} finally {{
      btn.disabled = false; btn.style.opacity = '1';
    }}
  }});
}})();
</script>"""


def _connections_body(service: "DbmService", editing: str | None) -> str:
    """连接管理：连接列表 + 新增/编辑面板。

    列表按项目分组，每行给出「这条连接能做什么」——有没有 writer（能不能写）、
    走不走跳板、有没有脱敏。这些原来要点进编辑面板才看得到，而它们恰恰决定了
    这条连接的风险面。
    """
    edit_cfg = None
    e_project = e_conn = ""
    if editing and "/" in editing:
        e_project, e_conn = editing.split("/", 1)
        proj = service.config.projects.get(e_project)
        edit_cfg = proj.connections.get(e_conn) if proj else None

    # 环境 → 项目 → 连接三层，同在一张表里（分表的话各表列宽各算各的，扫视时没有一条
    # 竖线可依）。环境在最外层是因为它决定风险：prod 排最前，你最该先看见的就是它们。
    # 环境成了分组标题，行里就不必再重复一个环境徽章。
    ENV_ORDER = ("prod", "staging", "dev", "local")
    tree: dict[str, dict[str, list]] = {}
    for pname, proj in service.config.projects.items():
        for cname, c in proj.connections.items():
            tree.setdefault(c.environment or "—", {}).setdefault(pname, []).append((cname, c))

    def env_key(env: str) -> tuple:
        return (ENV_ORDER.index(env), "") if env in ENV_ORDER else (len(ENV_ORDER), env)

    body = []
    for env in sorted(tree, key=env_key):
        projects = tree[env]
        n = sum(len(v) for v in projects.values())
        body.append(
            f"<tr class='env-row' style='--env:{_ENV_COLOR.get(env, '#64748b')}'>"
            f"<td colspan='4'>{_env_badge(env)}<span class='n'>{n} 条连接</span></td></tr>")
        for pname in sorted(projects):
            body.append(f"<tr class='proj-row'><td colspan='4'>{_esc(pname)}</td></tr>")
            for cname, c in sorted(projects[pname]):
                where = (_esc(c.database) if c.engine == "sqlite"
                         else f"{_esc(c.host)}:{_esc(c.port)}"
                              + (f" · {_esc(c.database)}" if c.database else ""))
                caps = []
                if c.writer is not None:
                    caps.append("<span class='cap cap-w' title='配了 writer 账号，"
                                "审批通过的写操作用它执行'>可写</span>")
                else:
                    caps.append("<span class='cap' title='没有 writer 账号，"
                                "这条连接只能读'>只读</span>")
                if c.jump_hosts:
                    hops = " → ".join(h.label() for h in c.jump_hosts)
                    caps.append(f"<span class='cap cap-ssh' title='{_esc(hops)}'>"
                                f"{len(c.jump_hosts)} 跳</span>")
                if c.policy.mask_columns:
                    cols = "、".join(c.policy.mask_columns)
                    caps.append(f"<span class='cap' title='{_esc(cols)}'>"
                                f"脱敏 {len(c.policy.mask_columns)} 列</span>")
                edit_url = (f"/admin/settings?tab=connections"
                            f"&edit={_esc(pname)}/{_esc(cname)}")
                body.append(
                    "<tr class='conn-row'>"
                    f"<td><div class='conn-line'>"
                    f"<a class='conn-name' href='{edit_url}'>{_esc(cname)}</a>"
                    f"<span class='conn-where mono muted' title='{where}'>{where}</span>"
                    f"</div></td>"
                    f"<td class='eng'>{_engine_icon(c.engine)}"
                    f"<span class='mono muted'>{_esc(c.engine)}</span></td>"
                    f"<td class='caps'>{''.join(caps)}</td>"
                    "<td class='acts'>"
                    f"<a class='btn btn-ghost btn-sm' href='{edit_url}'>编辑</a>"
                    "<form method='post' action='/admin/connections/delete' "
                    "onsubmit='return dbmConfirm(this)'>"
                    f"<input type='hidden' name='project' value='{_esc(pname)}'>"
                    f"<input type='hidden' name='connection' value='{_esc(cname)}'>"
                    "<button class='btn btn-reject btn-sm'>删除</button></form>"
                    "</td></tr>"
                )
    groups = ["<div class='tablewrap'><table class='conn-tbl'>"
              "<colgroup><col><col style='width:120px'>"
              "<col style='width:210px'><col style='width:150px'></colgroup>"
              "<thead><tr><th>连接</th><th>引擎</th><th>能力</th><th></th></tr>"
              f"</thead><tbody>{''.join(body)}</tbody></table></div>"] if body else []

    listing = "".join(groups) or (
        "<div class='set-empty'>还没有任何连接。点右上角「新增连接」，"
        "填好后可以先「测试连接」再保存。</div>")
    keyring_note = "" if _keyring_available() else (
        "<div class='errbar' style='margin-bottom:14px'>未安装 keyring，密码无法安全存储。"
        "请先 <code>pip install 'db-manage-mcp[keyring]'</code> 再重启服务。</div>")

    form = _connection_form(e_project, e_conn, edit_cfg, sorted(service.config.ssh_identities),
                            sorted(service.config.ssh_keys))
    back = "/admin/settings?tab=connections"
    auto_open = "document.getElementById('conn-modal').classList.add('open');" if edit_cfg else ""
    title = f"编辑 {_esc(e_project)}/{_esc(e_conn)}" if edit_cfg else "新增连接"
    return (
        f"{keyring_note}"
        "<section class='set-sec conn-sec'><header class='conn-hd'>"
        "<div><h3>连接</h3><p>agent 与查询台能连的库都在这里。密码写进系统钥匙串，"
        "配置文件只存引用。</p></div>"
        "<button class='btn btn-primary' "
        "onclick=\"document.getElementById('conn-modal').classList.add('open')\">"
        "＋ 新增连接</button>"
        f"</header>{listing}</section>"
        f"<div class='modalbg' id='conn-modal'><div class='modalbox conn-modal'>"
        f"<div class='conn-modal-hd'><h2>{title}</h2>"
        f"<button class='mclose' onclick=\"document.getElementById('conn-modal')"
        f".classList.remove('open');"
        f"if(location.search.indexOf('edit=')>=0)location.href='{back}'\">✕</button></div>"
        f"<div class='conn-modal-body'>{form}</div></div></div>"
        f"<script>{auto_open}"
        "document.getElementById('conn-modal').addEventListener('click',function(e){"
        "if(e.target===this){this.classList.remove('open');"
        f"if(location.search.indexOf('edit=')>=0)location.href='{back}';}}}});</script>"
    )


def _del_button(action: str, name: str, refs: list[str], what: str) -> str:
    if refs:
        return ("<button class='btn btn-ghost btn-sm' disabled "
                f"title='被引用，不能删除：{_esc('、'.join(refs))}'>删除</button>")
    return (f"<form method='post' action='{action}' style='display:inline' "
            "onsubmit='return dbmConfirm(this)'>"
            f"<input type='hidden' name='name' value='{_esc(name)}'>"
            f"<button class='btn btn-reject btn-sm' title='删除这条{what}'>删除</button></form>")


def _refs_html(refs: list[str]) -> str:
    return "、".join(_esc(r) for r in refs) if refs else "<span class='muted'>—</span>"


def _ssh_identities_body(service: "DbmService") -> str:
    """系统设置『SSH』tab：私钥库 + SSH 配置库。都只存路径引用，绝不读取或存储密钥内容。

    私钥库 = 名字 → 私钥路径，跳板和 SSH 配置按名字引用，换钥只改一处。
    SSH 配置 = 主机/用户/端口/私钥/known_hosts，跳板引用后留空的字段从这里继承。
    """
    from ..connections import identity_referers, key_referers

    cfg = service.config
    keys = sorted(cfg.ssh_keys)

    key_rows = "".join(
        f"<tr><td><code>{_esc(n)}</code></td><td class='mono'><code>{_esc(cfg.ssh_keys[n])}</code></td>"
        f"<td class='muted'>{_refs_html(key_referers(cfg, n))}</td>"
        f"<td class='acts'>{_del_button('/admin/ssh-keys/delete', n, key_referers(cfg, n), '私钥')}</td></tr>"
        for n in keys) or "<tr><td colspan='4' class='muted'>还没有私钥</td></tr>"
    # 已经在用、但还没收进私钥库的路径（旧配置都是直接写路径）：点一下填进下面的表单
    in_lib = set(cfg.ssh_keys.values())
    used = sorted({p for p in (
        [i.key_path for i in cfg.ssh_identities.values()]
        + [h.key_path for proj in cfg.projects.values()
           for c in proj.connections.values() for h in c.jump_hosts]) if p and p not in in_lib})
    suggest = ("<div class='ssh-suggest'><span class='muted'>已在用的路径：</span>"
               + "".join(f"<button type='button' class='chip-btn' data-path='{_esc(p)}'>{_esc(p)}</button>"
                         for p in used)
               + "</div><script>document.querySelectorAll('.ssh-suggest .chip-btn').forEach(function(b){"
                 "b.addEventListener('click',function(){var f=document.getElementById('key-add');"
                 "var p=b.dataset.path;f.path.value=p;"
                 "if(!f.name.value)f.name.value=p.split('/').pop().replace(/^id_/,'');"
                 "f.name.focus();});});</script>") if used else ""
    key_card = (
        "<section class='set-sec'><header><h3>私钥</h3>"
        "<p>给私钥起个名字，跳板和 SSH 配置按名字引用。同名保存即更新路径。"
        "私钥权限需 ≤600。</p></header>"
        "<div class='tablewrap'><table class='ssh-tbl'>"
        "<colgroup><col style='width:160px'><col><col style='width:220px'><col style='width:80px'></colgroup>"
        "<tr><th>名字</th><th>路径</th><th>被引用</th><th></th></tr>"
        f"{key_rows}</table></div>"
        f"{suggest}<form class='ssh-add' id='key-add' method='post' action='/admin/ssh-keys/save'>"
        "<input name='name' placeholder='名字，如 work' aria-label='私钥名' required>"
        "<input name='path' placeholder='~/.ssh/id_ed25519' aria-label='私钥路径' required class='grow'>"
        "<button class='btn btn-primary btn-sm' type='submit'>保存私钥</button></form></section>")

    idents = cfg.ssh_identities
    rows = []
    for name in sorted(idents):
        ident = idents[name]
        refs = identity_referers(cfg, name)
        target = ident.host or ""
        if target and ident.user:
            target = f"{ident.user}@{target}"
        if target and ident.port:
            target += f":{ident.port}"
        target_html = f"<code>{_esc(target)}</code>" if target else "<span class='muted'>—</span>"
        key_html = (f"<span class='tag'>{_esc(ident.key)}</span>" if ident.key
                    else f"<code title='直接写的路径'>{_esc(ident.key_path or '')}</code>")
        kh = (f"<code>{_esc(ident.known_hosts_path)}</code>" if ident.known_hosts_path
              else "<span class='muted'>—</span>")
        rows.append(
            f"<tr><td><code>{_esc(name)}</code></td><td class='mono'>{target_html}</td>"
            f"<td class='mono'>{key_html}</td><td class='mono'>{kh}</td>"
            f"<td class='muted'>{_refs_html(refs)}</td>"
            f"<td class='acts'>{_del_button('/admin/ssh-identities/delete', name, refs, 'SSH 配置')}</td></tr>")
    table = "".join(rows) or "<tr><td colspan='6' class='muted'>还没有 SSH 配置</td></tr>"
    key_opts = "".join(f"<option value='{_esc(n)}'>{_esc(n)}</option>" for n in keys)
    ident_card = (
        "<section class='set-sec'><header><h3>SSH 配置</h3>"
        "<p>一台常用跳板机的主机、用户、端口和私钥。连接的跳板引用它后，留空的字段从这里继承。"
        "同名保存即覆盖。</p></header>"
        "<div class='tablewrap'><table class='ssh-tbl'>"
        "<tr><th>名字</th><th>主机</th><th>私钥</th><th>known_hosts</th><th>被引用</th><th></th></tr>"
        f"{table}</table></div>"
        "<form class='ssh-add ssh-add-ident' method='post' action='/admin/ssh-identities/save'>"
        "<input name='name' placeholder='名字，如 prod-bastion' aria-label='配置名' required>"
        "<input name='host' placeholder='主机（可选）' aria-label='主机' class='grow'>"
        "<input name='user' placeholder='用户' aria-label='用户' class='w-user'>"
        "<input name='port' placeholder='22' aria-label='端口' type='number' class='w-port'>"
        "<select name='key' aria-label='私钥' required>"
        f"<option value=''>{'选择私钥' if keys else '先在上面添加私钥'}</option>{key_opts}</select>"
        "<input name='known_hosts_path' placeholder='known_hosts（可选）' aria-label='known_hosts 路径' class='grow'>"
        "<button class='btn btn-primary btn-sm' type='submit'>保存配置</button></form></section>")
    return key_card + ident_card


def mount(ctx: AdminContext) -> None:
    mcp = ctx.mcp
    service = ctx.service
    guard = ctx.guard
    _caller = ctx._caller

    @mcp.custom_route("/admin/connections", methods=["GET"])
    @guard
    async def _connections(req: Request) -> Response:
        # 连接管理已并入系统设置的『连接管理』tab；保留旧地址做重定向（含编辑参数）
        edit = req.query_params.get("edit")
        url = "/admin/settings?tab=connections" + (f"&edit={edit}" if edit else "")
        return RedirectResponse(url=url, status_code=303)

    @mcp.custom_route("/admin/connections/save", methods=["POST"])
    @guard
    async def _connection_save(req: Request) -> Response:
        from ..connections import ConnectionAdminError
        from ..service import QueryRejected
        f = await req.form()

        def _list(v: str, sep: str) -> list[str]:
            return [x.strip() for x in str(f.get(v) or "").split(sep) if x.strip()]

        try:
            port_raw = str(f.get("port") or "").strip()
            service.upsert_connection(
                str(f.get("project") or "").strip(),
                str(f.get("connection") or "").strip(),
                _caller(req),
                engine=str(f.get("engine") or "").strip(),
                environment=str(f.get("environment") or "dev").strip(),
                host=str(f.get("host") or "").strip() or None,
                port=int(port_raw) if port_raw else None,
                database=str(f.get("database") or "").strip() or None,
                user=str(f.get("user") or "").strip() or None,
                password=str(f.get("password") or "") or None,
                writer_user=str(f.get("writer_user") or "").strip() or None,
                writer_password=str(f.get("writer_password") or "") or None,
                jump_hosts=_parse_hop_rows(f),
                ssh_options_extra=_list("ssh_options_extra", " "),
                max_rows=int(str(f.get("max_rows") or "500")),
                mask_columns=_list("mask_columns", ","),
                mask_default_patterns=(
                    None if str(f.get("mask_default_patterns") or "") == ""
                    else str(f.get("mask_default_patterns")) in ("1", "on", "true")),
                force_privileged=str(f.get("force_privileged") or "") in ("1", "on", "true"),
                statement_timeout_s=int(str(f.get("statement_timeout_s") or "30")),
                write_timeout_s=int(str(f.get("write_timeout_s") or "600")),
            )
        except (ConnectionAdminError, QueryRejected, ValueError) as e:
            # 前端用 fetch 提交（Accept: json）→ 返回 JSON，页面 inline 提示、不清空表单
            if "application/json" in req.headers.get("accept", ""):
                return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
            body = f"<div class='card'><h2>保存失败</h2><p style='color:var(--danger-ink)'>{_esc(e)}</p>" \
                   f"<a href='/admin/settings?tab=connections'>← 返回</a></div>"
            return HTMLResponse(_page("保存失败", body, theme=ctx._theme()), status_code=400)
        if "application/json" in req.headers.get("accept", ""):
            return JSONResponse({"ok": True})
        return RedirectResponse(url="/admin/settings?tab=connections", status_code=303)

    @mcp.custom_route("/admin/connections/delete", methods=["POST"])
    @guard
    async def _connection_delete(req: Request) -> Response:
        from ..connections import ConnectionAdminError
        from ..service import QueryRejected
        f = await req.form()
        try:
            service.delete_connection(str(f.get("project")), str(f.get("connection")), _caller(req))
        except (ConnectionAdminError, QueryRejected) as e:
            return HTMLResponse(_page("删除失败", f"<div class='card'>{_esc(e)}</div>", theme=ctx._theme()), status_code=400)
        return RedirectResponse(url="/admin/settings?tab=connections", status_code=303)

    @mcp.custom_route("/admin/ssh-identities/save", methods=["POST"])
    @guard
    async def _ssh_identity_save(req: Request) -> Response:
        from ..connections import ConnectionAdminError
        f = await req.form()
        try:
            service.upsert_ssh_identity(
                str(f.get("name") or "").strip(),
                str(f.get("key_path") or "").strip() or None,
                str(f.get("known_hosts_path") or "").strip() or None,
                _caller(req),
                host=str(f.get("host") or "").strip() or None,
                user=str(f.get("user") or "").strip() or None,
                port=str(f.get("port") or "").strip() or None,
                key=str(f.get("key") or "").strip() or None,
            )
        except ConnectionAdminError as e:
            body = (f"<div class='card'><h2>保存失败</h2><p style='color:var(--danger-ink)'>{_esc(e)}</p>"
                    "<a href='/admin/settings?tab=ssh'>← 返回</a></div>")
            return HTMLResponse(_page("保存失败", body, theme=ctx._theme()), status_code=400)
        return RedirectResponse(url="/admin/settings?tab=ssh", status_code=303)

    @mcp.custom_route("/admin/ssh-identities/delete", methods=["POST"])
    @guard
    async def _ssh_identity_delete(req: Request) -> Response:
        from ..connections import ConnectionAdminError
        f = await req.form()
        try:
            service.delete_ssh_identity(str(f.get("name") or "").strip(), _caller(req))
        except ConnectionAdminError as e:
            body = (f"<div class='card'><h2>删除失败</h2><p style='color:var(--danger-ink)'>{_esc(e)}</p>"
                    "<a href='/admin/settings?tab=ssh'>← 返回</a></div>")
            return HTMLResponse(_page("删除失败", body, theme=ctx._theme()), status_code=400)
        return RedirectResponse(url="/admin/settings?tab=ssh", status_code=303)

    @mcp.custom_route("/admin/ssh-keys/save", methods=["POST"])
    @guard
    async def _ssh_key_save(req: Request) -> Response:
        """保存一把私钥。连接弹窗里「就地新增」走 JSON，SSH 设置页走表单提交后跳回。"""
        from ..connections import ConnectionAdminError
        f = await req.form()
        name = str(f.get("name") or "").strip()
        wants_json = "application/json" in req.headers.get("accept", "")
        try:
            service.upsert_ssh_key(name, str(f.get("path") or "").strip(), _caller(req))
        except ConnectionAdminError as e:
            if wants_json:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
            body = (f"<div class='card'><h2>保存失败</h2><p style='color:var(--danger-ink)'>{_esc(e)}</p>"
                    "<a href='/admin/settings?tab=ssh'>← 返回</a></div>")
            return HTMLResponse(_page("保存失败", body, theme=ctx._theme()), status_code=400)
        if wants_json:
            return JSONResponse({"ok": True, "name": name})
        return RedirectResponse(url="/admin/settings?tab=ssh", status_code=303)

    @mcp.custom_route("/admin/ssh-keys/delete", methods=["POST"])
    @guard
    async def _ssh_key_delete(req: Request) -> Response:
        from ..connections import ConnectionAdminError
        f = await req.form()
        try:
            service.delete_ssh_key(str(f.get("name") or "").strip(), _caller(req))
        except ConnectionAdminError as e:
            body = (f"<div class='card'><h2>删除失败</h2><p style='color:var(--danger-ink)'>{_esc(e)}</p>"
                    "<a href='/admin/settings?tab=ssh'>← 返回</a></div>")
            return HTMLResponse(_page("删除失败", body, theme=ctx._theme()), status_code=400)
        return RedirectResponse(url="/admin/settings?tab=ssh", status_code=303)

    def _form_fields(f) -> dict:  # noqa: ANN001
        port_raw = str(f.get("port") or "").strip()
        return {
            "engine": str(f.get("engine") or "").strip(),
            "environment": str(f.get("environment") or "dev").strip(),
            "host": str(f.get("host") or "").strip() or None,
            "port": int(port_raw) if port_raw else None,
            "database": str(f.get("database") or "").strip() or None,
            "user": str(f.get("user") or "").strip() or None,
            "password": str(f.get("password") or "") or None,
            "jump_hosts": _parse_hop_rows(f),
            "ssh_options": [x for x in str(f.get("ssh_options_extra") or "").split(" ") if x],
            "max_rows": int(str(f.get("max_rows") or "500")),
        }

    def _existing_password(project: str, connection: str) -> str | None:
        proj = service.config.projects.get(project)
        c = proj.connections.get(connection) if proj else None
        return c.password if c else None

    @mcp.custom_route("/admin/connections/test", methods=["POST"])
    @guard
    async def _connection_test(req: Request) -> Response:
        f = await req.form()
        fields = _form_fields(f)
        # 编辑时密码留空 → 用已存的引用测
        existing_pw = None
        if not fields["password"]:
            existing_pw = _existing_password(str(f.get("project") or ""), str(f.get("connection") or ""))
        res = service.probe_connection_fields(fields, existing_password=existing_pw)
        detail = []
        if res.version:
            detail.append(f"版本 {res.version}")
        if res.has_write is not None:
            if res.privileged:
                bits = []
                if res.is_superuser:
                    bits.append("超级用户/root")
                if res.has_write:
                    bits.append("有写权限")
                detail.append("⚠ 账号" + "、".join(bits) + "（只读连接不应使用）")
            else:
                detail.append("✓ 账号为最小权限只读账号")
        return JSONResponse({"ok": res.ok, "message": res.message,
                             "detail": " · ".join(detail), "privileged": res.privileged})

    @mcp.custom_route("/admin/connections/test-ssh", methods=["POST"])
    @guard
    async def _connection_test_ssh(req: Request) -> Response:
        f = await req.form()
        res = service.probe_ssh_fields(_form_fields(f))
        return JSONResponse({"ok": res.ok, "message": res.message})
