"""清痕 | Python 3.9+ · pip install "Flask>=3.1,<4" · python qinghen_web.py"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from threading import Timer
import re
import webbrowser

from flask import Flask, abort, render_template_string, request
from werkzeug.serving import make_server

app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=4096, TRUSTED_HOSTS=["127.0.0.1", "localhost"])

# Label, input hint, accepted shape, synthetic example
FIELDS = {
    "phone": ("手机号", "11 位大陆手机号", r"1[3-9][0-9]{9}", "13900000000"),
    "id": ("身份证", "18 位号码，末位可为 X", r"[0-9]{17}[0-9X]", "00000020000101000X"),
    "email": ("邮箱", "完整邮箱地址", r"[^@\s]+@[^@\s]+\.[^@\s]+", "demo@example.org"),
    "name": ("姓名", "姓名全称", r"[^\d\s][^\d]{0,59}", "示例小清"),
    "address": ("地址", "完整收件地址", r".{4,200}", "示例市清风路一号"),
    "account": ("账号", "登录用户名", r"\S{1,64}", "qing_demo"),
    "hash": ("密码哈希", "32、40 或 64 位十六进制摘要，请勿输入密码",
             r"(?:[a-f0-9]{32}|[a-f0-9]{40}|[a-f0-9]{64})", "ab" * 20),
    "qq": ("QQ号", "5 至 11 位 QQ 号码", r"[1-9][0-9]{4,10}", "10000001"),
}
PHONE_CASE = "b338d3fb7204d171515c79841b9afae05a1d15fba0fded91c925b0fe915e17a9"
# Independent mock scenarios. No actual breach records or remote API calls.
SOURCES = {
    "圆通": (["name", "phone", "address"], "快递面单",
           "开启隐私面单，遇到理赔电话请通过快递官方渠道核实。"),
    "随申码": (["name", "phone", "id"], "身份登记",
             "留意异常实名验证通知，切勿向来电者提供验证码。"),
    "京东": (["phone", "address", "account", "email"], "电商订单",
           "检查登录设备和收货地址，在官方应用内核实退款请求。"),
    "HIBP": (["email", "account", "hash", "qq"], "论坛账号",
             "更换重复使用的密码，启用双重验证并退出陌生设备。"),
}


def lookup(source, kind, value):
    keys, scenario, action = SOURCES[source]
    if kind not in keys:
        return None
    if value != FIELDS[kind][3]:
        if kind != "phone" or sha256(value.encode()).hexdigest() != PHONE_CASE:
            return None
    return dict(source=source, scenario=scenario, action=action,
                labels="、".join(FIELDS[k][0] for k in keys), keys=keys)


# Local 3-nearest-neighbor classifier. Synthetic training examples encode
# (source count, distinct field count, presence of identity/password data).
TRAINING = {
    "低风险": [(1, 1, 0), (1, 2, 0), (1, 3, 0)],
    "中风险": [(1, 4, 0), (2, 4, 0), (2, 5, 0)],
    "高风险": [(1, 3, 1), (1, 4, 1), (2, 5, 1), (3, 6, 0), (3, 6, 1), (4, 8, 1)],
}


def classify(hits, keys):
    if not hits:
        return "未命中"
    sensitive = int(bool(keys & {"id", "hash"}))
    distances = []
    for label, examples in TRAINING.items():
        for count, size, flag in examples:
            distance = (len(hits) - count)**2 + (len(keys) - size)**2 + 16 * (sensitive - flag)**2
            distances.append((distance, label))
    neighbors = [label for _, label in sorted(distances)[:3]]
    return max(neighbors, key=neighbors.count)


@app.after_request
def privacy(response):
    response.headers.update({
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                   "script-src 'unsafe-inline'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'",
    })
    return response


@app.route("/", methods=["GET", "POST"])
def home():
    kind = request.form.get("kind", "phone")
    if kind not in FIELDS:
        abort(400)
    context = dict(fields=FIELDS, sources=SOURCES, kind=kind)
    if request.method == "GET":
        return render_template_string(PAGE, **context)
    if request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
        abort(403)
    value = request.form.get("value", "").strip()
    if kind in ("email", "hash"):
        value = value.lower()
    elif kind == "id":
        value = value.upper()
    if not re.fullmatch(FIELDS[kind][2], value):
        return render_template_string(PAGE, error="请输入" + FIELDS[kind][1], **context), 400
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = pool.map(lambda source: lookup(source, kind, value), SOURCES)
        hits = [item for item in results if item]
    keys = {key for hit in hits for key in hit["keys"]}
    context.update(hits=hits, level=classify(hits, keys), total=len(keys),
                   timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    return render_template_string(PAGE, **context)

PAGE = r"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>清痕 · 个人信息泄露诊断</title>
<style>
*{box-sizing:border-box}
:root{color-scheme:dark;--mint:#69f1ca;--line:#263940;--soft:#a0b5be}
body{margin:0;background:radial-gradient(ellipse at 72% 0,#10343377,transparent 56%),#080f16;
color:#ecf6f6;font:15px/1.7 system-ui,"Microsoft Yahei",sans-serif;min-height:100vh}
main{width:min(920px,92%);margin:auto;padding-bottom:56px}
header,.row,article,.entry{display:flex;align-items:center;gap:14px}
header,.row{justify-content:space-between}
header{height:80px;border-bottom:1px solid var(--line);color:var(--soft);font-size:13px}
strong{font-size:23px;letter-spacing:3px;color:white;display:flex;gap:10px;align-items:center}
.logo{width:27px;height:31px;background:var(--mint);clip-path:polygon(50% 0,100% 16%,94% 68%,50% 100%,6% 68%,0 16%,19% 23%,24% 59%,50% 79%,75% 59%,80% 28%,50% 18%,19% 30%,0 16%)}
i{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--mint);box-shadow:0 0 12px #62ffd9;margin-right:8px}
.hero{position:relative;overflow:hidden;padding:50px 0 36px}
.radar{position:absolute;right:4%;top:9%;width:176px;aspect-ratio:1;border-radius:50%;
background:radial-gradient(circle at 64% 23%,#97ffe5 2px,transparent 4px),
radial-gradient(circle at 32% 63%,#63dfc2 2px,transparent 4px),
repeating-radial-gradient(circle,#57eaca42 0 1px,transparent 2px 21px),
conic-gradient(from 313deg,transparent,#53f6c864 84deg,#72ffdf 85deg,transparent 86deg)}
h1,h2,p{margin:0}
h1{font-size:clamp(26px,4vw,42px);letter-spacing:1px;margin:6px 0}
h2{font-size:19px}
small{color:var(--mint);letter-spacing:2px;font:13px monospace}
p,footer{color:var(--soft);font-size:14px}
section,form{background:#101c26;border:1px solid #2a414a;border-radius:20px;padding:30px;margin-bottom:22px}
.tabs,.sources{display:grid;grid-template-columns:repeat(8,1fr);gap:8px;margin:20px 0}
button,.tabs span,input{font:inherit;border:1px solid var(--line);border-radius:10px;padding:10px;color:#cadae0;background:#172630}
button,.tabs span{cursor:pointer;text-align:center}
.tabs span{display:block;padding:10px 0;font-size:14px}
.tabs input{position:absolute;opacity:0;width:1px;height:1px;padding:0}
:checked+span,button:hover,.tabs span:hover{color:var(--mint);background:#163b39;border-color:#48bba0}
:focus-visible,:focus-visible+span{outline:2px solid var(--mint)}
#query{min-width:0;flex:1;background:#09131c;padding:15px}
.primary{background:var(--mint);color:#07241f;font-weight:bold;padding:15px 32px}
.link{color:var(--mint);background:none;border:none;padding:4px;font-size:14px}
.sources{grid-template-columns:repeat(4,1fr);margin-bottom:0;border-top:1px solid var(--line);padding-top:20px}
.sources div{display:flex;align-items:center;gap:10px}
b{color:#87baff;background:#1c3248;border-radius:9px;display:grid;place-items:center;width:36px;height:36px;font-size:14px}
.sources div:nth-child(1) b{background:#33294d;color:#c7a5ff}
.sources div:nth-child(2) b{background:#153c36;color:var(--mint)}
.sources div:nth-child(3) b{background:#422931;color:#ff9e93}
article{border-top:1px solid var(--line);padding:16px 0;margin-top:10px}
article h2{min-width:64px}
.summary{margin:18px 0;padding:18px;background:#0b151e;border-radius:12px}
.level{font-size:25px;color:var(--mint);margin-right:12px}
.高风险,.error{color:#ff938c}.中风险{color:#ffcc7b}
footer{text-align:center;font-size:13px}
@media(max-width:760px){
.tabs{grid-template-columns:repeat(4,1fr)}.radar{display:none}
.sources{grid-template-columns:repeat(2,1fr);gap:16px}
section,form{padding:18px}.hero{padding:26px 0}header{height:64px}
.entry,article{align-items:stretch;flex-direction:column;gap:8px}
.row{flex-wrap:wrap}#query{font-size:16px}
}
</style></head><body><main>
<header><strong><span class="logo"></span>清痕</strong><span><i></i>本机运行 · 离线模式</span></header>
<div class="hero"><div class="radar"></div><small>QINGHEN / PRIVACY</small>
<h1>个人信息泄露诊断</h1><p>并行检索 4 个本地模拟库，评估潜在风险并获取防护建议。</p></div>
<form method="post" autocomplete="off">
<div class="row"><h2>选择查询类型</h2><button type="button" class="link" id="sample">填入示例</button></div>
<div class="tabs">
{% for key, field in fields.items() %}
<label><input type="radio" name="kind" value="{{key}}" data-hint="{{field[1]}}" data-example="{{field[3]}}"
{% if key==kind %}checked{% endif %}><span>{{field[0]}}</span></label>
{% endfor %}
</div>
<div class="entry"><input id="query" name="value" aria-label="查询内容" required maxlength="254"
spellcheck="false" placeholder="请输入{{fields[kind][1]}}">
<button class="primary" type="submit">一键诊断　→</button></div>
{% if error %}<p class="error" role="alert">{{error}}</p>{% endif %}
<div class="sources">
{% for source in sources %}<div><b>{{["YT","申","JD","H;"][loop.index0]}}</b>{{source}}</div>{% endfor %}
</div></form>
{% if hits is defined %}
<section id="report">
<div class="row"><h2>模拟诊断报告 · {{fields[kind][0]}}</h2>
<button id="export">导出 HTML 报告</button></div>
<div class="summary"><span class="level {{level}}">{{level}}</span>命中 {{hits|length}} / 4 个来源 · 涉及 {{total}} 类字段
<p>本地 AI 评估 · KNN 模型根据来源数、字段数及是否涉及身份证或密码哈希分级。</p></div>
{% for hit in hits %}
<article><h2>{{hit.source}}</h2><div>{{hit.scenario}} · {{hit.labels}}<p>{{hit.action}}</p></div></article>
{% else %}<p>本地样本中没有匹配记录。实际泄露情况仍需通过相关平台核实。</p>{% endfor %}
<p>{{timestamp}} · 仅供演示，所有来源与字段组合均为模拟。</p>
</section>
{% endif %}
<footer>查询内容仅在本机处理，不保存查询历史。导出报告已省略输入原文。</footer>
</main><script>
const form = document.querySelector('form');
const query = document.querySelector('#query');
form.onchange = event => {
  if (event.target.name !== 'kind') return;
  query.value = '';
  query.placeholder = '请输入' + event.target.dataset.hint;
  document.querySelector('.error')?.remove();
  document.querySelector('#report')?.remove();
  query.focus();
};
document.querySelector('#sample').onclick = () => {
  query.value = form.querySelector(":checked").dataset.example;
  query.focus();
};
const report = document.querySelector('#report');
if (report) {
  report.scrollIntoView({block:'nearest'});
  document.querySelector('#export').onclick = () => {
    const page = document.documentElement.cloneNode(true);
    page.querySelectorAll('form,script,button,header span:last-child:not(.logo),.hero p').forEach(node => node.remove());
    const file = new Blob(['<!doctype html>', page.outerHTML], {type:'text/html;charset=utf-8'});
    const link = document.createElement('a');
    link.href = URL.createObjectURL(file);
    link.download = '清痕-模拟诊断报告.html';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  };
}
</script></body></html>"""


def main():
    with make_server("127.0.0.1", 0, app, threaded=True) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"清痕已启动 {url}  按 Ctrl+C 退出", flush=True)
        Timer(0.4, webbrowser.open, args=(url,)).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
