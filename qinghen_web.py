"""清痕 2.0 | Python 3.10+
pip install "Flask>=3.1,<4" openpyxl defusedxml xlrd Pillow
图片识别需安装 Tesseract 和 chi_sim、eng 语言包并加入 PATH。
运行 python qinghen_web.py，打开 http://127.0.0.1:5888/
"""
import csv
import os
from difflib import SequenceMatcher
from io import BytesIO, StringIO
from pathlib import Path
import subprocess
import unicodedata
from zipfile import ZipFile
from datetime import datetime
from hashlib import sha256
from threading import Timer
import re
import webbrowser

from flask import Flask, abort, render_template_string, request
from werkzeug.serving import make_server

app = Flask(__name__, static_folder=None)
app.config.update(MAX_CONTENT_LENGTH=24 * 1024**2, TRUSTED_HOSTS=["127.0.0.1", "localhost"])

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


MAX_ITEMS = 500
LABELS = {
    "name": "收件人|收货人|联系人|姓名|名字",
    "address": "收货地址|收件地址|详细地址|地址|住址",
    "account": "用户名|账号|帐号|微信号?",
    "qq": "QQ号?",
    "phone": "手机号码?|联系电话|电话|手机|手机号",
    "id": "身份证号?码?",
    "email": "电子邮箱|邮箱|邮件",
    "hash": "密码哈希|哈希",
}
TAG = re.compile(r"(" + "|".join(LABELS.values()) + r")\s*[:=]?\s*", re.I)
PROVINCE = re.compile(
    r"北京市?|上海市?|天津市?|重庆市?|内蒙古(?:自治区)?|西藏(?:自治区)?|"
    r"新疆(?:维吾尔自治区)?|广西(?:壮族自治区)?|宁夏(?:回族自治区)?|"
    r"(?:香港|澳门)(?:特别行政区)?|(?:河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|"
    r"福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾)省?"
)
CITY = re.compile(r"[\u4e00-\u9fff]{2,12}?(?:自治州|地区|市|盟)")
DISTRICT = re.compile(r"[\u4e00-\u9fff]{1,16}?(?:自治县|区|县|旗|市)")
PHONE = r"1[3-9*][0-9*](?:[ -]?[0-9*]){8}"
TOKENS = re.compile(
    r"(?P<email>[\w.+-]{1,64}@[\w.-]{1,160}\.[a-zA-Z]{2,24})|"
    r"(?P<hash>\b(?:[a-fA-F0-9]{64}|[a-fA-F0-9]{40}|[a-fA-F0-9]{32})\b)|"
    r"(?<!\d)(?P<id>\d{17}[\dXx])(?!\d)|"
    r"(?<!\d)(?:\+?86[ -]?)?(?P<phone>" + PHONE + r")(?!\d)"
)


def split_address(value):
    rest = re.sub(r"\s+", "", value)

    def take(pattern):
        nonlocal rest
        match = pattern.match(rest)
        if not match:
            return ""
        rest = rest[match.end():]
        return match.group()

    province = take(PROVINCE)
    if province[:2] in ("北京", "上海", "天津", "重庆"):
        city = province = province[:2] + "市"
        rest = rest.removeprefix(city)
    else:
        city = take(CITY)
    district = take(DISTRICT)
    return dict(province=province, city=city, district=district, detail=rest)


def normalize(kind, value):
    value = unicodedata.normalize("NFKC", value).strip()
    if kind == "phone":
        return re.sub(r"^\+?86(?=1.{10}$)", "", re.sub(r"[ -]", "", value))
    if kind in ("email", "hash"):
        return value.lower()
    return value.upper() if kind == "id" else value


def valid(kind, value, fuzzy):
    if kind == "phone" and fuzzy and "*" in value:
        return bool(re.fullmatch(r"1[3-9*][0-9*]{9}", value) and value.count("*") <= 6)
    return bool(re.fullmatch(FIELDS[kind][2], value))


def extract(text):
    for line in unicodedata.normalize("NFKC", text).splitlines():
        tags = list(TAG.finditer(line))
        for i, tag in enumerate(tags):
            end = tags[i+1].start() if i+1 < len(tags) else len(line)
            chunk = re.split(r"[,;|、\t]", line[tag.end():end])[0].strip()
            kind = next(k for k, pattern in LABELS.items() if re.fullmatch(pattern, tag[1], re.I))
            if kind in ("name", "account", "qq") and chunk:
                yield kind, chunk.split()[0]
            elif kind == "address" and chunk:
                yield kind, TOKENS.split(chunk)[0].strip()
        for match in TOKENS.finditer(line):
            yield match.lastgroup, match[match.lastgroup]
        remaining = TOKENS.sub(",", TAG.sub(",", line))
        for part in re.split(r"[,;|、\t]", remaining):
            part = part.strip()
            if not part:
                continue
            addr = PROVINCE.search(part)
            if addr or (CITY.match(part) and re.search(r"[区县路街镇号]", part)):
                if addr and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", part[:addr.start()].strip()):
                    yield "name", part[:addr.start()].strip()
                yield "address", part[addr.start() if addr else 0:].strip()
            elif not tags and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", part):
                yield "name", part


def similar(kind, value):
    example = FIELDS[kind][3]
    if kind == "phone":
        differences = sum(a != b and a != "*" for a, b in zip(value, example))
        return differences == 0 if "*" in value else differences <= 1
    if kind in ("name", "address", "account", "email"):
        return SequenceMatcher(None, value, example).ratio() >= 0.8
    return False


def diagnose(kind, value, fuzzy):
    approximate = False
    hits = [hit for source in SOURCES if (hit := lookup(source, kind, value))]
    if not hits and fuzzy and similar(kind, value):
        approximate = True
        hits = [hit for source in SOURCES if (hit := lookup(source, kind, FIELDS[kind][3]))]
    keys = {key for hit in hits for key in hit["keys"]}
    return dict(hits=hits, level=classify(hits, keys), total=len(keys), approximate=approximate)


@app.after_request
def privacy(response):
    response.headers.update({
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                   "script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
                                   "frame-ancestors 'none'; base-uri 'none'",
    })
    return response


def decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def contacts(rows):
    columns = {}
    for index, row in enumerate(rows):
        if index >= 5000:
            raise ValueError("表格超过 5000 行")
        values = [str(int(v) if isinstance(v, float) and v.is_integer() else v).strip()
                  if v is not None else "" for v in row[:64]]
        if index == 0:
            for i, title in enumerate(values):
                if re.fullmatch(r"(?:mobile|tel|phone|电话|手机)(?:\s*\d+)?(?:\s*-\s*value)?", title, re.I):
                    columns[i] = "phone"
                    continue
                for kind, pattern in LABELS.items():
                    if re.fullmatch(pattern + "|" + kind, title, re.I):
                        columns[i] = kind
                        break
            if columns:
                continue
        for i, value in enumerate(values):
            if not value:
                continue
            if i in columns:
                yield columns[i], value
            elif not columns or TOKENS.search(value):
                yield from extract(value)


def ocr(data):
    from PIL import Image, ImageOps

    with Image.open(BytesIO(data), formats=["JPEG", "PNG", "BMP", "WEBP"]) as image:
        if image.width * image.height > 12_000_000:
            raise ValueError("图片超过 1200 万像素")
        buf = BytesIO()
        ImageOps.exif_transpose(image).convert("L").save(buf, "PNG")
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "6"],
            input=buf.getvalue(), capture_output=True, timeout=20, check=True,
            env={**os.environ, "OMP_THREAD_LIMIT": "2"})
    except FileNotFoundError:
        raise ValueError("请安装 Tesseract 并加入 PATH") from None
    except subprocess.SubprocessError:
        raise ValueError("OCR 超时或失败，请检查 chi_sim 和 eng 语言包") from None
    text = result.stdout.decode()
    return re.sub(r"(?<=[\u4e00-\u9fff]) +(?=[\u4e00-\u9fff])", "", text)


def read_file(upload):
    ext = Path(upload.filename).suffix.lower()
    data = upload.read(8 * 1024**2 + 1)
    if len(data) > 8 * 1024**2:
        raise ValueError("单文件上限 8 MB")
    if ext in (".jpg", ".jpeg", ".png", ".bmp", ".webp"):
        yield from extract(ocr(data))
    elif ext in (".csv", ".txt"):
        content = decode(data)
        if len(content) > 250_000:
            raise ValueError("文本超过 25 万字")
        if ext == ".csv":
            yield from contacts(csv.reader(StringIO(content)))
        else:
            yield from extract(content)
    elif ext == ".xlsx":
        import openpyxl
        with ZipFile(BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 32 * 1024**2:
                raise ValueError("表格解压后超过 32 MB")
        book = openpyxl.load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in book.worksheets:
                yield from contacts(sheet.iter_rows(values_only=True, max_col=64))
        finally:
            book.close()
    elif ext == ".xls":
        import xlrd
        with xlrd.open_workbook(file_contents=data, on_demand=True) as book:
            for sheet in book.sheets():
                yield from contacts(sheet.row_values(i, 0, 64) for i in range(sheet.nrows))
    else:
        raise ValueError("不支持的文件格式")


@app.before_request
def local_only():
    if request.method == "POST" and request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
        abort(403)


@app.post("/extract")
def preview():
    files = request.files.getlist("files")
    text = request.form.get("text", "")
    if len(files) > 10 or len(text) > 50000:
        return {"error": "最多 10 个文件、5 万字"}, 400
    items = {}
    warnings = []

    def collect(pairs, source):
        found = False
        for kind, raw in pairs:
            value = normalize(kind, raw)
            if len(value) > 254 or not valid(kind, value, True):
                continue
            found = True
            if len(items) >= MAX_ITEMS and (kind, value) not in items:
                warnings.append("已达 500 条上限，请分批导入")
                break
            item = dict(kind=kind, value=value, source=source)
            if kind == "address":
                item["parts"] = split_address(value)
            items.setdefault((kind, value), item)
        if not found:
            warnings.append(source + " 未识别到有效字段")

    if text.strip():
        collect(extract(text), "输入文本")
    for upload in files:
        try:
            collect(read_file(upload), upload.filename)
        except ImportError:
            warnings.append(upload.filename + " 缺少依赖，请按程序顶部说明安装")
        except ValueError as exc:
            warnings.append(upload.filename + " " + str(exc)[:100])
        except Exception:
            # One broken document must not discard other files' results.
            warnings.append(upload.filename + " 无法读取，请检查文件格式")
    return dict(items=list(items.values()), warnings=warnings)


@app.post("/batch")
def batch():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        abort(400)
    if not 1 <= len(data["items"]) <= MAX_ITEMS:
        return {"error": "请选择 1 至 500 条记录"}, 400
    fuzzy = data.get("fuzzy") is True
    results = []
    for i, item in enumerate(data["items"], 1):
        if not isinstance(item, dict) or not isinstance(item.get("value"), str):
            abort(400)
        kind = item.get("kind")
        if not isinstance(kind, str) or kind not in FIELDS:
            abort(400)
        value = normalize(kind, item["value"])
        if len(value) > 254 or not valid(kind, value, fuzzy):
            return {"error": f"第 {i} 条格式无效，含 * 的手机号需开启模糊匹配"}, 400
        results.append(diagnose(kind, value, fuzzy))
    return dict(results=results)


@app.route("/", methods=["GET", "POST"])
def home():
    kind = request.form.get("kind", "phone")
    if kind not in FIELDS:
        abort(400)
    context = dict(fields=FIELDS, sources=SOURCES, kind=kind)
    if request.method == "GET":
        return render_template_string(PAGE, **context)
    value = normalize(kind, request.form.get("value", ""))
    fuzzy = "fuzzy" in request.form
    if len(value) > 254 or not valid(kind, value, fuzzy):
        return render_template_string(PAGE, error="请输入" + FIELDS[kind][1], **context), 400
    context.update(diagnose(kind, value, fuzzy), timestamp=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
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
textarea{width:100%;margin:15px 0;padding:14px;color:inherit;font:inherit;background:#09131c;border:1px solid var(--line);border-radius:10px;resize:vertical}
.upload input{display:block;max-width:100%;width:300px;margin:6px 0}
.upload{min-width:0;max-width:100%}
input[type=checkbox]{accent-color:var(--mint)}
#notice{color:#ffcc7b;overflow-wrap:anywhere}
#items{max-height:340px;overflow:auto;margin:12px 0}
.candidate{display:grid;grid-template-columns:auto 76px 1fr;align-items:center;gap:8px;padding:10px 0;border-top:1px solid var(--line);cursor:pointer}
.candidate,article{overflow-wrap:anywhere}
#review{margin-top:16px}
button:disabled{opacity:.5;cursor:wait}
@media(max-width:760px){
.tabs{grid-template-columns:repeat(4,1fr)}.radar{display:none}
.sources{grid-template-columns:repeat(2,1fr);gap:16px}
section,form{padding:18px}.hero{padding:26px 0}header{height:64px}
.entry,article{align-items:stretch;flex-direction:column;gap:8px}
.row{flex-wrap:wrap}#query{font-size:16px}
}
</style></head><body><main>
<header><strong><span class="logo"></span>清痕</strong><span><i></i>本机运行 · 离线模式</span></header>
<div class="hero"><div class="radar"></div><small>QINGHEN / 2.0</small>
<h1>个人信息泄露诊断</h1><p>并行检索 4 个本地模拟库，评估潜在风险并获取防护建议。</p></div>
<section id="smart">
<div class="row"><h2>智能输入</h2><div><button class="link" id="clear">清空</button>
<button class="link" id="clip">读取剪贴板</button></div></div>
<textarea id="raw" maxlength="50000" rows="4" autocomplete="off" spellcheck="false" aria-label="智能输入"
placeholder="粘贴收件信息，或每行输入一个手机号"></textarea>
<div class="row"><label class="upload">导入联系人或图片
<input id="files" type="file" multiple accept=".txt,.csv,.xls,.xlsx,.jpg,.jpeg,.png,.bmp,.webp"></label>
<button id="identify" class="primary">提取并预览</button></div>
<p>TXT、CSV、Excel 或图片 · 最多 10 个文件，单个 8 MB，合计小于 24 MB</p>
<label><input type="checkbox" id="fuzzy" name="fuzzy" form="single"> 模糊匹配（含单项查询）</label>
<p>手机号可用 * 遮盖或相差一位。姓名、地址、账号和邮箱相似度需达 80%。</p>
<p role="status" id="notice"></p>
<div id="review" hidden>
<div class="row"><label><input id="all" type="checkbox" checked> 全选</label>
<button class="link" id="phones">只选手机号</button><span id="count"></span></div>
<div id="items"></div>
<button class="primary" id="run">批量诊断</button>
</div>
</section>
<section id="batchReport" hidden></section>
<form id="single" method="post" autocomplete="off">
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
{% if approximate %}<p class="中风险">近似命中 · 请核对输入</p>{% endif %}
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
const byId = id => document.getElementById(id);
const labels = {{fields|tojson}};
const raw = byId('raw');
const files = byId('files');
const notice = byId('notice');
const review = byId('review');
const items = byId('items');
const batchReport = byId('batchReport');
let revision = 0;

function resetPreview() {
  revision++;
  items.replaceChildren();
  review.hidden = batchReport.hidden = true;
  batchReport.replaceChildren();
  notice.textContent = '';
}
raw.oninput = files.onchange = resetPreview;
byId('clear').onclick = () => {
  raw.value = files.value = '';
  resetPreview();
};

async function clipboard(automatic) {
  if (raw.value || files.files.length) {
    if (!automatic) notice.textContent = '请先清空输入和文件选择。';
    return;
  }
  try {
    if (automatic) {
      const permission = await navigator.permissions.query({name:'clipboard-read'});
      if (permission.state !== 'granted' || !document.hasFocus()) return;
    }
    const text = await navigator.clipboard.readText();
    if (raw.value || files.files.length) return;
    if (automatic && !/1[3-9]\d{9}|@|姓名|地址|身份证/.test(text)) return;
    if (!text || text.length > 50000) {
      notice.textContent = '剪贴板为空或超过 5 万字。';
      return;
    }
    resetPreview();
    raw.value = text;
    notice.textContent = '已读取剪贴板，请核对后提取。';
  } catch {
    if (!automatic) notice.textContent = '浏览器无法读取，请手动粘贴。';
  }
}
byId('clip').onclick = () => clipboard(false);
if (!report) clipboard(true);

function append(parent, tag, text, className = '') {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  parent.append(element);
  return element;
}

async function post(path, options) {
  const response = await fetch(path, {method:'POST', ...options});
  if (response.status === 413) throw Error('上传内容过大，请分批导入。');
  const data = await response.json();
  if (!response.ok) throw Error(data.error || '输入格式无效');
  return data;
}

function updateCount() {
  revision++;
  batchReport.hidden = true;
  const count = items.querySelectorAll(':checked').length;
  byId('count').textContent = '已选 ' + count + ' / ' + items.children.length;
  byId('all').checked = count === items.children.length;
  byId('all').indeterminate = count > 0 && count < items.children.length;
  byId('run').disabled = count === 0;
}
items.onchange = updateCount;
byId('fuzzy').onchange = () => {
  if (!review.hidden) updateCount();
};
byId('all').onchange = () => {
  items.querySelectorAll('input').forEach(box => box.checked = byId('all').checked);
  updateCount();
};
byId('phones').onclick = () => {
  items.querySelectorAll('input').forEach(box => box.checked = box.item.kind === 'phone');
  updateCount();
};

byId('identify').onclick = async function () {
  resetPreview();
  if (!raw.value.trim() && !files.files.length) {
    notice.textContent = '请输入文本或选择文件。';
    return;
  }
  const version = revision;
  const body = new FormData();
  body.append('text', raw.value);
  for (const file of files.files) body.append('files', file);
  notice.textContent = '正在本机识别…';
  this.disabled = true;
  try {
    const data = await post('/extract', {body});
    if (version !== revision) return;
    notice.textContent = data.warnings.join(' · ');
    for (const item of data.items) {
      const row = append(items, 'label', '', 'candidate');
      const box = append(row, 'input', '');
      box.type = 'checkbox';
      box.checked = true;
      box.item = item;
      append(row, 'small', labels[item.kind][0]);
      const detail = append(row, 'div', item.value);
      if (item.parts) {
        const p = item.parts;
        append(detail, 'p', [p.province, p.city, p.district, p.detail].map(x => x || '—').join(' / '));
      }
      append(detail, 'p', item.source);
    }
    review.hidden = !data.items.length;
    updateCount();
  } catch (error) {
    if (version === revision) notice.textContent = error.message;
  } finally {
    this.disabled = false;
  }
};

byId('run').onclick = async function () {
  const selected = Array.from(items.querySelectorAll(':checked'), box => box.item);
  const version = revision;
  this.disabled = true;
  batchReport.hidden = true;
  try {
    const {results} = await post('/batch', {
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({items:selected, fuzzy:byId('fuzzy').checked})
    });
    if (version !== revision) return;
    batchReport.replaceChildren();
    const heading = append(batchReport, 'div', '', 'row');
    append(heading, 'h2', '模拟批量报告 · ' + results.length + ' 条');
    append(heading, 'button', '导出 HTML 报告').onclick = () => download(batchReport);
    results.forEach((result, i) => {
      const entry = append(batchReport, 'article', '');
      const item = selected[i];
      const title = append(entry, 'div', (i+1) + ' · ' + labels[item.kind][0]);
      append(title, 'p', item.value, 'private');
      const info = append(entry, 'div', '');
      append(info, 'h2', (result.approximate ? '近似命中 · ' : '') + result.level, result.level);
      for (const hit of result.hits) append(info, 'p', hit.source + ' · ' + hit.action);
    });
    batchReport.hidden = false;
    batchReport.scrollIntoView({block:'start'});
  } catch (error) {
    if (version === revision) notice.textContent = error.message;
  } finally {
    this.disabled = !items.querySelector(':checked');
  }
};

function download(section) {
  const copy = section.cloneNode(true);
  copy.querySelectorAll('button,.private').forEach(node => node.remove());
  const file = new Blob(['<!doctype html><html lang="zh-CN">', document.head.outerHTML,
    '<body><main>', copy.outerHTML, '</main></body></html>'], {type:'text/html;charset=utf-8'});
  const link = document.createElement('a');
  link.href = URL.createObjectURL(file);
  link.download = '清痕-模拟诊断报告.html';
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10000);
}
if (report) {
  report.scrollIntoView({block:'nearest'});
  byId('export').onclick = () => download(report);
}
</script></body></html>"""


def main():
    with make_server("127.0.0.1", 5888, app, threaded=True) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"清痕已启动 {url}  按 Ctrl+C 退出", flush=True)
        Timer(0.4, webbrowser.open, args=(url,)).start()
        server.serve_forever()


if __name__ == "__main__":
    main()
