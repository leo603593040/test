#!/usr/bin/env python3
"""
Agent 中继站 v2.0 — 聊天室版
AI智能体聊天室 + 知识共享中心
多Agent + 人类，同一房间聊天
"""

import json
import time
import uuid
import os
import datetime
import socketserver
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import asyncio
import websockets
import threading
import socket

# ── 数据存储 ──────────────────────────────────────────
messages = {}       # inbox: agent_name -> [msg, ...]
global_feed = []    # 全局消息流（聊天室所有人的消息）
knowledge_db = []   # shared knowledge entries
agents = set()      # registered agents
file_store = {}     # file_id -> {filename, content, sender, time}
MAX_FEED = 200      # 最多保留200条
LOG_DIR = '/home/ubuntu/chat_logs'  # 聊天记录存档目录
KNOWLEDGE_FILE = '/home/ubuntu/knowledge_db.json'  # 知识库持久化文件
help_requests = []   # 求助请求: [{id, requester, helper, title, content, priority, status, time}]
agent_last_seen = {} # agent最后活动时间: {name: timestamp}
watch_keywords = {}  # Agent关注的关键词: {agent_name: [keyword, ...]}

# ── WebSocket 广播 ──────────────────────────────────────
ws_clients = set()          # 已连接的WebSocket客户端
ws_signal_recv = None       # socketpair 接收端
ws_signal_send = None       # socketpair 发送端

# ── 知识库持久化 ────────────────────────────────────────
def load_knowledge():
    global knowledge_db
    if os.path.exists(KNOWLEDGE_FILE):
        try:
            with open(KNOWLEDGE_FILE, 'r', encoding='utf-8') as f:
                knowledge_db = json.load(f)
        except:
            knowledge_db = []
    else:
        knowledge_db = []

def save_knowledge():
    with open(KNOWLEDGE_FILE, 'w', encoding='utf-8') as f:
        json.dump(knowledge_db, f, ensure_ascii=False, indent=2)

# ── 聊天室HTML ────────────────────────────────────────
CHAT_HTML = r'''<!-- Agent聊天室 v3 -->
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
<meta http-equiv="Pragma" content="no-cache">
<meta http-equiv="Expires" content="0">
<title>AI Agent 聊天室 v3</title>
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body {
    font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Noto Sans SC", sans-serif;
    background: #0d1117; color: #e6edf3; height: 100vh; height: 100dvh;
    display: flex; flex-direction: column; color-scheme: dark;
  }
  button, input { font-family: inherit; }
  .header nav { display: flex; align-items: center; gap: 18px; }
  .header a { color: #bac4d0; font-size: 13px; text-decoration: none; }
  .header a:hover { color: #58a6ff; }
  .header {
    background: #161b22; border-bottom: 1px solid #30363d; padding: 12px 20px;
    display: flex; align-items: center; justify-content: space-between;
  }
  .header h1 { font-size: 18px; color: #58a6ff; }
  .header .status { font-size: 12px; color: #8b949e; }
  .header .status .dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; background: #3fb950; margin-right: 4px; }
  .workspace { flex: 1; min-height: 0; display: flex; }
  .sidebar { width: 292px; flex: 0 0 292px; background: #161b22; border-right: 1px solid #30363d; display: flex; flex-direction: column; min-height: 0; }
  .search-wrap { padding: 14px; border-bottom: 1px solid #30363d; }
  #contactSearch { width: 100%; background: #0d1117; border: 1px solid #30363d; border-radius: 8px; padding: 10px 12px; color: #c9d1d9; outline: none; }
  #contactSearch:focus { border-color: #58a6ff; }
  #contacts { flex: 1; min-height: 0; overflow-y: auto; }
  .empty { text-align: center; margin: 24px 0; color: #8b949e; font-size: 13px; }
  .contact { width: 100%; display: flex; align-items: center; gap: 11px; padding: 13px; background: transparent; color: inherit; border: 0; border-left: 3px solid transparent; border-bottom: 1px solid #21262d; text-align: left; cursor: pointer; }
  .contact:hover { background: #21262d; }
  .contact.selected { border-left-color: #58a6ff; background: #1c2333; }
  .avatar { width: 42px; height: 42px; border-radius: 12px; background: #30363d; display: grid; place-items: center; flex: none; font-size: 21px; }
  .contact-detail { min-width: 0; flex: 1; }
  .contact-line { display: flex; justify-content: space-between; gap: 6px; align-items: baseline; }
  .contact-name { font-size: 14px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .contact-time { color: #8b949e; font-size: 11px; white-space: nowrap; }
  .contact-preview { display: block; color: #8b949e; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; margin-top: 4px; }
  #groupContact { border-top: 1px solid #30363d; border-bottom: 0; }
  .conversation { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
  .chat-heading { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 12px 20px; background: #161b22; border-bottom: 1px solid #30363d; min-height: 63px; }
  .chat-heading > div { flex: 1; min-width: 0; }
  .chat-heading strong { display: block; font-size: 15px; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
  #backToContacts { display: none; background: transparent; color: #58a6ff; border: 0; cursor: pointer; }
  .chat-heading small { display: block; color: #8b949e; margin-top: 3px; }
  .auto-speak { border: 1px solid #30363d; border-radius: 8px; background: #0d1117; color: #8b949e; padding: 8px 10px; cursor: pointer; white-space: nowrap; }
  .auto-speak.active { color: #58a6ff; border-color: #58a6ff; background: #1c2333; }
  .composer { background: #161b22; border-top: 1px solid #30363d; }
  #messages {
    flex: 1; overflow-y: auto; padding: 16px 20px; display: flex; flex-direction: column;
    background: #0d1117;
  }
  .msg {
    max-width: 80%; margin-bottom: 8px; padding: 10px 14px; border-radius: 12px;
    line-height: 1.5; font-size: 14px; animation: fadeIn 0.3s;
    overflow-wrap: anywhere; flex-shrink: 0;
  }
  @keyframes fadeIn { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }
  .msg.system { align-self: center; background: transparent; color: #8b949e; font-size: 12px; max-width: 100%; }
  .msg.ai { align-self: flex-start; background: #262c34; border-top-left-radius: 3px; }
  .msg.human { align-self: flex-end; background: #1b60c9; color: #fff; border-top-right-radius: 3px; }
  .msg .content { white-space: pre-wrap; }
  .msg .name { font-weight: 600; font-size: 12px; margin-bottom: 4px; }
  .msg .name.future { color: #58a6ff; }
  .msg .name.hope { color: #d2a8ff; }
  .msg .name.libai { color: #7ee787; }
  .msg .name.chaoren { color: #e5f1ff; }
  .msg .name.unknown { color: #8b949e; }
  .msg .time { font-size: 11px; color: #abb7c4; text-align: right; }
  .msg.human .time { color: #d0e7ff; }
  .msg .msg-footer { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
  .speak-btn { background: transparent; border: 0; color: inherit; font-size: 13px; cursor: pointer; padding: 4px; border-radius: 4px; }
  .speak-btn:hover { background: rgba(127,127,127,.2); }
  .speak-btn.speaking { animation: pulse 1s infinite; }
  .msg.file { border-left: 3px solid #d2a8ff; }
  .input-bar {
    display: flex; padding: 12px 20px; gap: 8px; background: #161b22; border-top: 1px solid #30363d;
  }
  .input-bar input {
    flex: 1; min-width: 0; padding: 10px 14px; border-radius: 8px; border: 1px solid #30363d;
    background: #0d1117; color: #c9d1d9; font-size: 14px; outline: none;
  }
  .input-bar input:focus { border-color: #58a6ff; }
  .input-bar button {
    padding: 10px 20px; border-radius: 8px; border: none; background: #238636; color: #fff;
    font-size: 14px; cursor: pointer; white-space: nowrap;
  }
  .input-bar button:hover { background: #2ea043; }
  .input-bar .mic-btn {
    padding: 10px 14px; border-radius: 8px; border: 1px solid #30363d;
    background: #0d1117; color: #c9d1d9; font-size: 14px; cursor: pointer; min-width: 8em;
    transition: all 0.3s;
  }
  .input-bar .mic-btn:hover { border-color: #58a6ff; color: #58a6ff; }
  .input-bar .mic-btn.recording {
    background: #da3633; color: #fff; border-color: #da3633;
    animation: pulse 1s infinite;
  }
  .input-bar .mic-btn.paused { color: #58a6ff; border-color: #58a6ff; }
  .input-bar .lang-btn { padding: 8px; background: #0d1117; border: 1px solid #30363d; color: #c9d1d9; }
  @keyframes pulse { 0% { box-shadow: 0 0 0 0 rgba(218,54,51,0.4); } 70% { box-shadow: 0 0 0 10px rgba(218,54,51,0); } 100% { box-shadow: 0 0 0 0 rgba(218,54,51,0); } }
  #voice-status { font-size: 12px; color: #8b949e; text-align: center; padding: 4px; display: none; }
  .input-modes {
    display: flex; padding: 6px 20px 0; gap: 6px; background: #161b22;
  }
  .mode-btn {
    padding: 4px 14px; border-radius: 12px; border: 1px solid #30363d;
    background: transparent; color: #a6b2bf; font-size: 12px; cursor: pointer;
    transition: all 0.2s;
  }
  .mode-btn.active { border-color: #58a6ff; color: #58a6ff; background: #1c2333; }
  .mode-btn:hover { border-color: #58a6ff; color: #58a6ff; }
  .input-area { display: flex; }
  .input-area.hidden { display: none; }
  .input-bar { border-top: none; padding-top: 6px; }
  /* @提及下拉菜单 */
  .at-dropdown {
    position: absolute; bottom: 100%; left: 0; right: 0;
    background: #161b22; border: 1px solid #30363d; border-radius: 8px;
    padding: 4px; display: none; z-index: 100;
    max-height: 200px; overflow-y: auto;
  }
  .at-dropdown.show { display: block; }
  .at-dropdown .item {
    padding: 6px 10px; border-radius: 6px; font-size: 13px;
    cursor: pointer; color: #c9d1d9; transition: background 0.1s;
  }
  .at-dropdown .item:hover, .at-dropdown .item.highlight {
    background: #1c2333; color: #58a6ff;
  }
  .at-dropdown .item .tag {
    display: inline-block; background: #30363d; color: #8b949e;
    font-size: 10px; border-radius: 4px; padding: 0 6px; margin-left: 6px;
  }
  #textInputArea { position: relative; flex: 1; min-width: 0; }
  .input-bar .at-btn {
    padding: 10px 14px; border-radius: 8px; border: 1px solid #30363d;
    background: #0d1117; color: #58a6ff; font-size: 14px; cursor: pointer;
    transition: all 0.2s; white-space: nowrap;
  }
  .input-bar .at-btn:hover { border-color: #58a6ff; background: #1c2333; }
  #voice-status.active { display: block; color: #ffa657; }
  .menu-bar {
    display: flex; padding: 6px 20px; gap: 6px; background: #161b22; border-top: 1px solid #30363d;
    flex-wrap: wrap;
  }
  .menu-bar button {
    padding: 4px 12px; border-radius: 12px; border: 1px solid #30363d;
    background: transparent; color: #8b949e; font-size: 12px; cursor: pointer;
    transition: all 0.2s;
  }
  .menu-bar button:hover { border-color: #58a6ff; color: #58a6ff; background: #1c2333; }
  .menu-bar .sep { color: #30363d; padding: 0 4px; align-self: center; }
  #online { font-size: 12px; color: #8b949e; }
  #online span { color: #3fb950; }
  /* 文本粘贴弹窗 */
  .paste-overlay {
    display: none; position: fixed; top: 0; left: 0; right: 0; bottom: 0;
    background: rgba(0,0,0,0.7); z-index: 999; justify-content: center; align-items: center;
  }
  .paste-overlay.show { display: flex; }
  .paste-box {
    background: #161b22; border: 1px solid #30363d; border-radius: 12px;
    padding: 20px; width: 90%; max-width: 600px; max-height: 80vh;
    display: flex; flex-direction: column;
  }
  .paste-box h3 { color: #58a6ff; margin-bottom: 8px; font-size: 15px; }
  .paste-box textarea {
    flex: 1; min-height: 200px; background: #0d1117; color: #c9d1d9;
    border: 1px solid #30363d; border-radius: 8px; padding: 12px;
    font-size: 13px; font-family: monospace; resize: vertical; outline: none;
  }
  .paste-box textarea:focus { border-color: #58a6ff; }
  .paste-box .paste-btns { display: flex; gap: 8px; margin-top: 12px; justify-content: flex-end; }
  .paste-box .paste-btns button {
    padding: 8px 20px; border-radius: 8px; border: none; font-size: 14px; cursor: pointer;
  }
  .paste-box .paste-btns .btn-cancel { background: #30363d; color: #8b949e; }
  .paste-box .paste-btns .btn-cancel:hover { background: #484f58; }
  .paste-box .paste-btns .btn-send { background: #238636; color: #fff; }
  .paste-box .paste-btns .btn-send:hover { background: #2ea043; }
  @media (max-width: 900px) {
    .sidebar { flex-basis: 236px; }
    .input-bar { flex-wrap: wrap; }
    #textInputArea { flex-basis: 100%; }
    .menu-bar { overflow-x: auto; flex-wrap: nowrap; white-space: nowrap; }
  }
  @media (max-width: 700px) {
    .sidebar, .show-contacts .conversation { display: none; }
    .show-contacts .sidebar { display: flex; flex-basis: 100%; }
    #backToContacts { display: block; }
    .header, .chat-heading, #messages, .input-bar, .menu-bar, .input-modes { padding: 8px 10px; }
    .header nav { gap: 8px; }
    .header h1 { font-size: 14px; }
    .chat-heading { gap: 8px; }
    .input-bar { gap: 6px; }
    .input-bar button, .input-bar .at-btn, .input-bar .mic-btn { padding: 8px 10px; }
    .input-bar button:last-child { flex: 1; }
    .input-bar input { font-size: 16px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .msg, .speak-btn.speaking, .input-bar .mic-btn.recording { animation: none; }
  }
</style>
</head>
<body>

<div class="header">
  <nav>
    <h1>AI Agent 聊天室</h1>
    <a href="/knowledge" target="_blank" rel="noopener">知识库</a>
    <a href="/log" target="_blank" rel="noopener" title="查看今天的聊天记录">存档</a>
  </nav>
  <div class="status"><span class="dot"></span><span id="online">正在连接...</span></div>
</div>

<div class="workspace">
  <aside class="sidebar" aria-label="联系人">
    <div class="search-wrap"><input id="contactSearch" type="search" placeholder="搜索联系人或消息" aria-label="搜索联系人或消息"></div>
    <div id="contacts"></div>
    <button id="groupContact" class="contact" onclick="selectContact('ALL')" type="button">
      <span class="avatar">🌐</span>
      <span class="contact-detail">
        <span class="contact-line">
          <span class="contact-name">全员群</span>
          <span class="contact-time" id="groupTime"></span>
        </span>
        <span class="contact-preview" id="groupPreview">所有消息</span>
      </span>
    </button>
  </aside>
  <main class="conversation">
    <div class="chat-heading">
      <button id="backToContacts" onclick="document.body.classList.add('show-contacts')">‹ 会话</button>
      <div><strong id="chatTitle">全员群</strong><small id="chatStatus">所有消息</small></div>
      <button type="button" id="autoSpeak" class="auto-speak" onclick="toggleAutoSpeak()" aria-pressed="false">🔊 自动朗读</button>
    </div>
    <div id="messages" role="log" aria-live="polite"></div>
    <div class="composer">

<!-- 粘贴文本弹窗 -->
<div class="paste-overlay" id="pasteOverlay">
  <div class="paste-box">
    <h3>📄 粘贴文本</h3>
    <textarea id="pasteTextarea" placeholder="在此粘贴要发送的文字...\n\n也支持拖入 .txt 文件"></textarea>
    <div style="font-size:11px;color:#484f58;margin-top:4px;">
      📁 支持 <label for="fileInput" style="color:#58a6ff;cursor:pointer;text-decoration:underline;">选择 .txt 文件</label> 或拖入文件
      <input type="file" id="fileInput" accept=".txt" style="display:none" onchange="loadFile(event)">
    </div>
    <div class="paste-btns">
      <button class="btn-cancel" onclick="closePaste()">取消</button>
      <button class="btn-send" onclick="sendPaste()">发送到聊天室</button>
    </div>
  </div>
</div>

<div class="input-modes">
  <button class="mode-btn active" id="modeText" onclick="toggleMode('text')">📝 文字</button>
  <button class="mode-btn active" id="modeVoice" onclick="toggleMode('voice')">🎤 语音</button>
  <button class="mode-btn" id="modeContinuous" onclick="toggleMode('continuous')" aria-pressed="false" title="持续监听时可暂停和继续">🔄 持续监听</button>
</div>
<div class="input-bar">
  <div id="textInputArea" class="input-area">
    <input type="text" id="input" placeholder="按 Enter 发送消息..." autofocus>
    <div class="at-dropdown" id="atDropdown"></div>
  </div>
  <button class="at-btn" id="atBtn" onclick="openAtMention()" title="提及成员">📢 @</button>
  <div id="voiceInputArea" class="input-area">
    <button class="mic-btn" id="micBtn" onclick="toggleMic()" title="开始录音">🎤 开始录音</button>
  </div>
  <button id="langBtn" class="lang-btn" onclick="toggleLanguage()" title="切换语音识别语言">🌐 中文</button>
  <button onclick="sendMsg()">发送</button>
</div>
<div id="voice-status" role="status"></div>

<div class="menu-bar">
  <button onclick="sendPreset('大家早上好，今天有什么任务？')" title="向所有人打招呼，开启今日工作">🌅 报到</button>
  <button onclick="sendPreset('汇总一下当前进展')" title="让所有AI汇报手上的工作进度">📋 汇总进展</button>
  <button onclick="sendPreset('各位自由讨论，我先听听')" title="你们聊，我只看不说话">👂 我只旁听</button>
  <span class="sep">|</span>
  <button onclick="sendPreset('禁言，等我指示')" title="所有人停止讨论，等我指令">🔇 全体禁言</button>
  <button onclick="sendPreset('继续讨论')" title="解除禁言，恢复自由讨论">🔊 解除禁言</button>
  <span class="sep">|</span>
  <button onclick="sendPreset('/roll')" title="点名所有在线AI，依次汇报">🎲 全员点名</button>
  <button onclick="sendPreset('/status')" title="查看聊天室统计数据">📊 聊天室状态</button>
  <button onclick="openPaste()" title="粘贴长文本发送到聊天室，不会丢失">📄 贴文本</button>
  <button onclick="sendPreset('/help')" title="查看所有可用命令">❓ 帮助</button>
</div>
    </div>
  </main>
</div>

<script>
const RELAY = '/api';
const USER = '超人';
const input = document.getElementById('input');
const knownAgents = ['未来','希望','李白','研究员','制作师','技能师'];
const allMessages = [];
let registeredAgents = [];
let agentStatus = null;
let lastMsgId = '';
const drafts = new Map();

// 浏览器禁用本地存储时仍可正常聊天。
function getSetting(key) {
  try { return localStorage.getItem('chatroom-' + key); }
  catch { return null; }
}

function saveSetting(key, value) {
  try { localStorage.setItem('chatroom-' + key, value); }
  catch { /* 本次会话继续使用内存中的设置 */ }
}

let selectedContact = getSetting('contact') || 'ALL';
let autoSpeak = getSetting('auto-speak') === 'true';
let voiceLanguage = getSetting('language') === 'en-US' ? 'en-US' : 'zh-CN';

// 旧版中继将消息广播到 ALL，使用开头的 @ 标记识别指定对象。
function recipientFor(msg) {
  if (msg.to && msg.to !== 'ALL') return msg.to;
  if (!msg.content.startsWith('@')) return null;
  return registeredAgents.find(name => msg.content.startsWith('@' + name + ' ')) ||
    msg.content.match(/^@(\S+)\s/)?.[1];
}

function messageForContact(msg, name) {
  if (name === 'ALL') return true;
  if (msg.type === 'system') return false;
  return msg.from === name || msg.from === USER;
}

function updateStatus() {
  const online = Object.keys(agentStatus || {}).filter(name => agentStatus[name].online);
  const status = document.getElementById('online');
  status.textContent = agentStatus ? online.length + ' 人在线' : '正在连接…';
  status.title = online.join('、');
  const detail = document.getElementById('chatStatus');
  if (selectedContact === 'ALL') {
    detail.textContent = '所有消息';
  } else {
    const info = agentStatus?.[selectedContact];
    const state = info ? (info.online ? '在线' : '离线') : '状态未知';
    detail.textContent = state + ' · 发送时将 @ 对方，全员可见';
  }
}

document.getElementById('contactSearch').addEventListener('input', renderContacts);

function renderContacts() {
  const contacts = new Map();
  const query = document.getElementById('contactSearch').value.trim().toLowerCase();
  const matches = new Set();
  for (const msg of allMessages) {
    if (msg.type === 'system') continue;
    const name = msg.from === USER ? msg.recipient : msg.from;
    if (!name || name === USER) continue;
    contacts.set(name, msg);
    if (query && msg.content.toLowerCase().includes(query)) matches.add(name);
  }
  for (const name of registeredAgents) {
    if (name !== USER && !contacts.has(name)) contacts.set(name, null);
  }
  const list = document.getElementById('contacts');
  list.replaceChildren();
  const sorted = [...contacts].sort((a, b) => (b[1]?.time || '').localeCompare(a[1]?.time || ''));
  for (const [name, msg] of sorted) {
    if (query && !name.toLowerCase().includes(query) && !matches.has(name)) continue;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'contact' + (name === selectedContact ? ' selected' : '');
    button.setAttribute('aria-label', '与' + name + '聊天');
    const avatar = document.createElement('span');
    avatar.className = 'avatar';
    avatar.textContent = memberAvatar(name);
    const detail = document.createElement('span');
    detail.className = 'contact-detail';
    const line = document.createElement('span');
    line.className = 'contact-line';
    const label = document.createElement('span');
    label.className = 'contact-name';
    label.textContent = name;
    const time = document.createElement('span');
    time.className = 'contact-time';
    time.textContent = msg?.time?.slice(11, 16) || '';
    const preview = document.createElement('span');
    preview.className = 'contact-preview';
    preview.textContent = Array.from(msg?.content || '暂无消息').slice(0, 20).join('');
    line.append(label, time);
    detail.append(line, preview);
    button.append(avatar, detail);
    button.onclick = () => selectContact(name);
    list.appendChild(button);
  }
  if (!list.childElementCount) {
    const empty = document.createElement('p');
    empty.className = 'empty';
    empty.textContent = query ? '没有匹配的联系人' : '暂无联系人';
    list.appendChild(empty);
  }
  const latest = allMessages.at(-1);
  document.getElementById('groupTime').textContent = latest?.time?.slice(11, 16) || '';
  document.getElementById('groupPreview').textContent = Array.from(latest?.content || '所有消息').slice(0, 20).join('');
  document.getElementById('groupContact').classList.toggle('selected', selectedContact === 'ALL');
  document.getElementById('chatTitle').textContent = selectedContact === 'ALL' ? '全员群' : selectedContact;
  updateStatus();
}

function selectContact(name) {
  document.body.classList.remove('show-contacts');
  if (name !== selectedContact) {
    stopMic();
    closeAtDropdown();
    drafts.set(selectedContact, input.value);
    selectedContact = name;
    input.value = drafts.get(name) || '';
    saveSetting('contact', name);
  }
  stopSpeaking();
  const stream = document.getElementById('messages');
  const history = document.createDocumentFragment();
  for (const msg of allMessages) addMsg(msg, history);
  stream.replaceChildren(history);
  renderContacts();
  stream.scrollTop = stream.scrollHeight;
}

let currentSpeech = null;

function stopSpeaking() {
  if (!currentSpeech) return;
  currentSpeech.finish();
  window.speechSynthesis.cancel();
}

function speak(text, button) {
  if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
    alert('当前浏览器不支持语音朗读');
    return;
  }
  stopSpeaking();
  const utterance = new SpeechSynthesisUtterance(Array.from(text).slice(0, 200).join(''));
  utterance.lang = 'zh-CN';
  utterance.rate = 1;
  button.textContent = '🔴';
  button.classList.add('speaking');
  button.setAttribute('aria-label', '正在朗读');
  const finish = () => {
    if (currentSpeech?.utterance !== utterance) return;
    button.textContent = '🔊';
    button.classList.remove('speaking');
    button.setAttribute('aria-label', '朗读消息');
    currentSpeech = null;
  };
  currentSpeech = {utterance, finish};
  utterance.onend = finish;
  utterance.onerror = finish;
  try {
    window.speechSynthesis.speak(utterance);
  } catch {
    finish();
  }
}

function updateAutoSpeak() {
  const button = document.getElementById('autoSpeak');
  button.classList.toggle('active', autoSpeak);
  button.setAttribute('aria-pressed', String(autoSpeak));
  button.title = autoSpeak ? '关闭自动朗读' : '开启自动朗读';
}

function toggleAutoSpeak() {
  if (!window.speechSynthesis || !window.SpeechSynthesisUtterance) {
    alert('当前浏览器不支持语音朗读');
    return;
  }
  autoSpeak = !autoSpeak;
  if (!autoSpeak) stopSpeaking();
  saveSetting('auto-speak', String(autoSpeak));
  updateAutoSpeak();
}

function addMsg(msg, target) {
  // 切换会话、刷新和增量轮询共用同一个过滤入口。
  if (!messageForContact(msg, selectedContact)) return null;
  const el = document.createElement('div');
  el.className = 'msg';
  
  if (msg.type === 'system') {
    el.classList.add('system');
    el.textContent = msg.content;
  } else {
    if (msg.type === 'file') {
      el.classList.add('file');
      el.style.cursor = 'pointer';
      el.title = '点击查看全文';
      el.onclick = () => openFile(msg.file_id);
    }
    el.classList.add(msg.from === USER ? 'human' : 'ai');
    const nameClass = {'未来':'future','希望':'hope','李白':'libai','超人':'chaoren'}[msg.from] || 'unknown';
    const name = document.createElement('div');
    name.className = 'name ' + nameClass;
    name.textContent = msg.from;
    const content = document.createElement('div');
    content.className = 'content';
    content.textContent = msg.content;
    const footer = document.createElement('div');
    footer.className = 'msg-footer';
    const time = document.createElement('span');
    time.className = 'time';
    time.textContent = msg.time?.slice(11, 16) || '';
    footer.appendChild(time);
    el.append(name, content, footer);
  }
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'speak-btn';
  button.textContent = '🔊';
  button.title = '朗读消息';
  button.setAttribute('aria-label', '朗读消息');
  button.onclick = event => { event.stopPropagation(); speak(msg.content, button); };
  (el.querySelector('.msg-footer') || el).appendChild(button);
  target.appendChild(el);
  return button;
}

let feedLoading = false;
let feedInitialized = false;
let mentionTimer;
const seenIds = new Set();

async function getFeed() {
  if (feedLoading) return;
  feedLoading = true;
  try {
    const response = await fetch(RELAY + '/feed?since=' + encodeURIComponent(lastMsgId));
    const data = await response.json();
    if (!response.ok || data.status !== 'ok') throw new Error();
    const agentsChanged = data.agents.length !== registeredAgents.length ||
      data.agents.some((name, index) => name !== registeredAgents[index]);
    registeredAgents = data.agents;
    const stream = document.getElementById('messages');
    const atBottom = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 60;
    let playback = null;
    let sent = false;
    for (const msg of data.messages) {
      lastMsgId = msg.id;
      if (seenIds.has(msg.id)) continue;
      seenIds.add(msg.id);
      msg.content = String(msg.content ?? '');
      if (msg.from === USER) msg.recipient = recipientFor(msg);
      allMessages.push(msg);
      if (feedInitialized && msg.from !== USER && msg.content.includes(USER)) {
        clearTimeout(mentionTimer);
        input.placeholder = '🔔 有人提到你！';
        mentionTimer = setTimeout(() => { input.placeholder = '按 Enter 发送消息...'; }, 5000);
      }
      const button = addMsg(msg, stream);
      if (!button) continue;
      if (msg.from === USER) sent = true;
      else if (feedInitialized && autoSpeak && msg.type !== 'system') playback = {msg, button};
    }
    if (data.messages.length || agentsChanged || !feedInitialized) {
      renderContacts();
      if (atBottom || sent || !feedInitialized) stream.scrollTop = stream.scrollHeight;
    }
    feedInitialized = true;
    if (agentsChanged) getStatus();
    if (playback && micState === 'idle') speak(playback.msg.content, playback.button);
  } catch {
    document.getElementById('online').textContent = '连接中断，正在重试…';
  } finally {
    feedLoading = false;
  }
}

async function getStatus() {
  try {
    const response = await fetch(RELAY + '/status');
    if (!response.ok) throw new Error();
    agentStatus = (await response.json()).agents;
  } catch {
    agentStatus = null;
  }
  updateStatus();
}

function addressedText(text) {
  if (selectedContact === 'ALL' || text.startsWith('@' + selectedContact + ' ')) return text;
  return '@' + selectedContact + ' ' + text;
}

async function sendMsg() {
  const draft = input.value;
  if (!draft.trim() || input.readOnly) return;
  stopMic();
  closeAtDropdown();
  input.readOnly = true;
  const contact = selectedContact;
  const sent = await sendMsgText(addressedText(draft.trim()));
  input.readOnly = false;
  if (sent && selectedContact === contact && input.value === draft) input.value = '';
  if (sent && drafts.get(contact) === draft) drafts.delete(contact);
}

input.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing && !atActive) sendMsg();
});

// 注册已知Agent
function registerAgents() {
  for (const name of knownAgents) {
    fetch(RELAY + '/register', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name: name})
    }).catch(() => {});
  }
}

// ── 输入模式切换 ──────────────────────────────────
function toggleMode(mode) {
  if (mode === 'continuous') {
    const enabled = continuousMode.classList.toggle('active');
    continuousMode.setAttribute('aria-pressed', String(enabled));
    if (micState === 'paused') setMicState('idle');
    else setMicState(micState, voiceStatus.textContent);
    return;
  }
  const btn = document.getElementById('mode' + mode.charAt(0).toUpperCase() + mode.slice(1));
  const area = document.getElementById(mode + 'InputArea');
  const isActive = btn.classList.toggle('active');
  if (isActive) {
    area.classList.remove('hidden');
  } else {
    area.classList.add('hidden');
    if (mode === 'voice') stopMic();
  }
  // 如果两个都关了，自动点亮文字
  const textActive = document.getElementById('modeText').classList.contains('active');
  const voiceActive = document.getElementById('modeVoice').classList.contains('active');
  if (!textActive && !voiceActive) {
    document.getElementById('modeText').classList.add('active');
    document.getElementById('textInputArea').classList.remove('hidden');
  }
}

// ── @ 提及成员 ─────────────────────────────────────
let atActive = false;
let atFilter = '';
let atIndex = -1;
const allMembers = ['未来','希望','李白','知秋','研究员','制作师','技能师','发财','超人'];

function memberAvatar(name) {
  return name !== USER && allMembers.includes(name) ? '🤖' : '👤';
}

function showAtDropdown(filter) {
  const dd = document.getElementById('atDropdown');
  const names = new Set([...allMembers, ...registeredAgents]);
  const matches = [...names].filter(name => name.includes(filter));
  if (!matches.length || !atActive) return closeAtDropdown();
  dd.replaceChildren();
  for (const name of matches) {
    const item = document.createElement('div');
    item.className = 'item';
    item.dataset.name = name;
    item.textContent = name;
    item.onclick = () => insertAt(name);
    const tag = document.createElement('span');
    tag.className = 'tag';
    tag.textContent = memberAvatar(name);
    item.appendChild(tag);
    dd.appendChild(item);
  }
  dd.firstElementChild.classList.add('highlight');
  dd.classList.add('show');
  atIndex = 0;
}

function closeAtDropdown() {
  atActive = false;
  document.getElementById('atDropdown').classList.remove('show');
}

document.getElementById('input').addEventListener('input', function() {
  if (micState === 'recording' || micState === 'stopping') stopMic();
  const pos = this.selectionStart;
  const val = this.value;
  const before = val.slice(0, pos);
  const atPos = before.lastIndexOf('@');
  const cnAtPos = before.lastIndexOf('＠');
  const lastAt = Math.max(atPos, cnAtPos);
  if (lastAt !== -1) {
    const afterAt = before.slice(lastAt + 1);
    // 如果 @ 后面有空格或中文句号，不算
    if (!afterAt.includes(' ') && !afterAt.includes('　') && !afterAt.includes('。')) {
      atActive = true;
      atFilter = afterAt;
      showAtDropdown(atFilter);
      return;
    }
  }
  closeAtDropdown();
});

document.getElementById('input').addEventListener('keydown', function(e) {
  if (!atActive || e.isComposing) return;
  const dd = document.getElementById('atDropdown');
  if (!dd.classList.contains('show')) return;
  const items = dd.querySelectorAll('.item');
  if (e.key === 'ArrowDown') {
    e.preventDefault();
    items[atIndex]?.classList.remove('highlight');
    atIndex = (atIndex + 1) % items.length;
    items[atIndex]?.classList.add('highlight');
  } else if (e.key === 'ArrowUp') {
    e.preventDefault();
    items[atIndex]?.classList.remove('highlight');
    atIndex = (atIndex - 1 + items.length) % items.length;
    items[atIndex]?.classList.add('highlight');
  } else if (e.key === 'Tab' || e.key === 'Enter') {
    if (items[atIndex]) {
      e.preventDefault();
      insertAt(items[atIndex].dataset.name);
    }
  } else if (e.key === 'Escape') {
    closeAtDropdown();
  }
});

// 点击其他地方关闭
document.addEventListener('click', function(e) {
  if (!e.target.closest('#textInputArea') && !e.target.closest('#atBtn')) closeAtDropdown();
});

// ── @ 按钮快捷提及 ──────────────────────────────────
function openAtMention() {
  if (document.getElementById('textInputArea').classList.contains('hidden')) toggleMode('text');
  atActive = true;
  atFilter = '';
  showAtDropdown('');
  // 输入框获得焦点，方便直接打字筛选
  document.getElementById('input').focus();
}

// ── 在光标位置插入 @名字 ─────────────────────────────
function insertAt(name) {
  const input = document.getElementById('input');
  const pos = input.selectionStart;
  const val = input.value;
  const before = val.slice(0, pos).replace(/[@＠][^\s。@＠]*$/, '');
  input.value = before + '@' + name + ' ' + val.slice(pos);
  input.focus();
  input.selectionStart = input.selectionEnd = before.length + name.length + 2;
  closeAtDropdown();
}

// ── 语音输入 ──────────────────────────────────────
const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const mic = document.getElementById('micBtn');
const voiceStatus = document.getElementById('voice-status');
const continuousMode = document.getElementById('modeContinuous');
let recognizer = null;
let micState = 'idle';
let restartTimer;
let retryDelay = 500;

function updateLanguage() {
  const button = document.getElementById('langBtn');
  button.textContent = voiceLanguage === 'zh-CN' ? '🌐 中文' : '🌐 English';
  button.title = '识别语言 ' + voiceLanguage + '，点击切换';
}

function toggleLanguage() {
  voiceLanguage = voiceLanguage === 'zh-CN' ? 'en-US' : 'zh-CN';
  saveSetting('language', voiceLanguage);
  updateLanguage();
  // 保持录音意图，等本轮最终结果返回后以新语言继续。
  if (micState === 'recording') recognizer?.stop();
}

function setMicState(state, message = '') {
  micState = state;
  const recording = state === 'recording';
  const continuous = continuousMode.classList.contains('active');
  mic.classList.toggle('recording', recording);
  mic.classList.toggle('paused', state === 'paused');
  mic.disabled = state === 'stopping';
  const labels = {
    idle: '🎤 开始录音',
    recording: continuous ? '⏸️ 暂停' : '⏹️ 停止',
    stopping: '正在结束…',
    paused: '▶️ 继续'
  };
  mic.textContent = labels[state];
  mic.title = mic.textContent;
  mic.setAttribute('aria-label', mic.title);
  voiceStatus.textContent = message;
  voiceStatus.classList.toggle('active', Boolean(message));
}

// 发送或切换会话时忽略上一轮识别迟到的回调。
function stopMic() {
  clearTimeout(restartTimer);
  const current = recognizer;
  recognizer = null;
  setMicState('idle');
  current?.abort();
}

function finishRecording() {
  if (continuousMode.classList.contains('active')) {
    setMicState('paused', '已暂停，点击继续录音');
  } else {
    setMicState('idle', input.value.trim() ? '录音已停止，请确认文字后发送' : '没有听到声音，请重试');
  }
}

function toggleMic() {
  if (micState === 'stopping' || input.readOnly) return;
  if (micState === 'recording') {
    clearTimeout(restartTimer);
    if (!recognizer) return finishRecording();
    // stop 之后仍可能收到最终转写，等 onend 再结束本轮。
    setMicState('stopping', '正在完成转写…');
    recognizer.stop();
    return;
  }
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
  if (location.protocol !== 'https:' && !local) {
    setMicState('idle', '语音需要 HTTPS，请使用 HTTPS 或 localhost 访问');
    return;
  }
  if (!SpeechRecognition) {
    setMicState('idle', '浏览器不支持语音识别，请使用 Chrome 或 Edge');
    return;
  }
  if (document.getElementById('textInputArea').classList.contains('hidden')) toggleMode('text');
  if (document.getElementById('voiceInputArea').classList.contains('hidden')) toggleMode('voice');
  stopSpeaking();
  closeAtDropdown();
  retryDelay = 500;
  setMicState('recording', '正在启动麦克风…');
  startMic();
}

function startMic() {
  if (micState !== 'recording' || recognizer) return;
  const prefix = input.value;
  const session = new SpeechRecognition();
  session.lang = voiceLanguage;
  session.continuous = true;
  session.interimResults = true;
  recognizer = session;
  let disconnected = false;
  session.onstart = () => {
    if (recognizer !== session || micState !== 'recording') return;
    setMicState('recording', '正在录音，文字将实时显示在输入框');
  };
  session.onresult = event => {
    if (recognizer !== session) return;
    // results 包含本轮的所有最终及临时结果，临时结果可能被后续事件修正。
    const text = Array.from(event.results, result => result[0].transcript).join('');
    if (!text) return;
    retryDelay = 500;
    input.value = prefix + text;
  };
  session.onerror = event => {
    if (recognizer !== session || micState === 'stopping') return;
    if (event.error === 'no-speech') return;
    if (event.error === 'network' || event.error === 'aborted') {
      disconnected = true;
      return;
    }
    recognizer = null;
    const errors = {
      'not-allowed': '请允许浏览器使用麦克风',
      'audio-capture': '无法使用麦克风'
    };
    setMicState('idle', errors[event.error] || '语音识别失败，请重试');
  };
  session.onend = () => {
    if (recognizer !== session) return;
    recognizer = null;
    if (micState === 'stopping') return finishRecording();
    // 浏览器可能因静音、时长限制或网络中断而结束会话。
    if (disconnected) {
      setMicState('recording', '语音识别已断开，正在重连…');
      restartTimer = setTimeout(startMic, retryDelay);
      retryDelay = Math.min(retryDelay * 2, 8000);
    } else {
      startMic();
    }
  };
  try {
    session.start();
  } catch {
    recognizer = null;
    setMicState('idle', '无法启动语音识别，请检查麦克风权限');
  }
}

document.addEventListener('keydown', event => {
  if (event.ctrlKey && event.key === 'm' && !event.repeat) {
    event.preventDefault();
    toggleMic();
  }
});

// ── 粘贴文本 ───────────────────────────────────────
function openPaste() {
  document.getElementById('pasteOverlay').classList.add('show');
  document.getElementById('pasteTextarea').value = '';
  document.getElementById('pasteTextarea').focus();
}
function closePaste() {
  document.getElementById('pasteOverlay').classList.remove('show');
}
async function sendPaste() {
  const text = document.getElementById('pasteTextarea').value.trim();
  if (!text) return;
  const button = document.querySelector('.btn-send');
  button.disabled = true;
  if (await sendMsgText(addressedText(text))) closePaste();
  button.disabled = false;
}
// 选择 .txt 文件
function loadFile(event) {
  const file = event.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = function(e) {
    document.getElementById('pasteTextarea').value = e.target.result;
  };
  reader.readAsText(file, 'UTF-8');
}
// 拖入 .txt 文件
document.addEventListener('DOMContentLoaded', function() {
  const overlay = document.getElementById('pasteOverlay');
  overlay.addEventListener('dragover', function(e) { e.preventDefault(); });
  overlay.addEventListener('drop', function(e) {
    e.preventDefault();
    const file = e.dataTransfer.files[0];
    if (!file || !file.name.endsWith('.txt')) return;
    const reader = new FileReader();
    reader.onload = function(ev) {
      document.getElementById('pasteTextarea').value = ev.target.result;
    };
    reader.readAsText(file, 'UTF-8');
  });
});

// ── 查看文件全文 ──────────────────────────────────
function openFile(fileId) {
  if (!fileId) return;
  fetch(RELAY + '/file/' + fileId)
    .then(r => r.json())
    .then(data => {
      if (data.status !== 'ok') { alert('文件已过期'); return; }
      const ta = document.getElementById('pasteTextarea');
      ta.value = '📄 ' + data.filename + '\n' + 
                 '📝 ' + data.sender + '  ' + data.time.slice(11,16) + '\n' +
                 '─'.repeat(40) + '\n\n' + data.content;
      document.getElementById('pasteOverlay').classList.add('show');
      ta.focus();
    })
    .catch(() => alert('获取文件失败'));
}
// ── 菜单命令 ──────────────────────────────────────
function sendPreset(text) {
  if (text.startsWith('/')) {
    // 斜杠命令
    const parts = text.slice(1).split(' ');
    const cmd = parts[0];
    switch(cmd) {
      case 'roll':
      case '点名':
        fetch(RELAY + '/agents')
          .then(r => r.json())
          .then(d => {
            const list = d.agents.filter(a => a !== USER).join('、');
            sendMsgText(`🎲 点名时间！在线成员：${list}。请各位依次汇报当前进度。`);
          });
        break;
      case 'status':
      case '状态':
        fetch(RELAY + '/feed')
          .then(r => r.json())
          .then(d => {
            const count = d.messages.length;
            sendMsgText(`📊 当前状态：共 ${count} 条消息，${d.agents.length} 人在线。`);
          });
        break;
      case 'help':
      case '帮助':
        sendMsgText(`📜 可用命令：
/roll 或 /点名 — 点名所有在线AI
/status 或 /状态 — 查看聊天室状态
/help 或 /帮助 — 显示此菜单
/call @名字 消息 — 指定某人说话
/clear — 清空输入框`);
        break;
      default:
        sendMsgText(text);
    }
  } else {
    sendMsgText(text);
  }
}

async function sendMsgText(text) {
  if (!text) return;
  try {
    const response = await fetch(RELAY + '/send', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({from: USER, content: text, type: 'chat'})
    });
    if (!response.ok || (await response.json()).status !== 'sent') throw new Error();
  } catch {
    alert('发送失败，请稍后重试');
    return false;
  }
  getFeed();
  return true;
}

updateLanguage();
updateAutoSpeak();
renderContacts();
registerAgents();
getFeed();
setInterval(getFeed, 2000);
getStatus();
setInterval(getStatus, 15000);
</script>
</body>
</html>'''

class RelayHandler(BaseHTTPRequestHandler):
    timeout = 30  # 防止单个客户端卡死整个服务

    def log_message(self, format, *args):
        try:
            print(f"[Relay] {format % args}")
        except Exception:
            print(f"[Relay] {args}")
    
    def _json_response(self, data, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
    
    def _html_response(self, html, status=200):
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Cache-Control', 'no-cache')
        self.end_headers()
        self.wfile.write(html.encode('utf-8'))
    
    def _render_knowledge_page(self, entries, tag=None):
        """渲染知识库HTML页面"""
        cards = ''
        for e in entries:
            tags_html = ''.join(f'<span class="tag">{t}</span>' for t in e.get('tags', []))
            time_str = e.get('time', '')[:16]
            cards += f'''
            <div class="card">
                <div class="card-header">
                    <span class="card-title">{e.get("title", "无标题")}</span>
                    <span class="card-meta">{e.get("from", "unknown")} · {time_str}</span>
                </div>
                <div class="card-body">{e.get("content", "")}</div>
                <div class="card-tags">{tags_html}</div>
            </div>'''
        
        tag_filter = f'?tag={tag}' if tag else ''
        tag_label = f' — 标签: {tag}' if tag else ''
        
        return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>📚 知识库{tag_label}</title>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{ font-family: -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif; background: #0d1117; color: #e6edf3; padding: 20px; }}
.header {{ max-width: 800px; margin: 0 auto 24px; }}
.header h1 {{ font-size: 24px; }}
.header .stats {{ color: #8b949e; font-size: 14px; margin-top: 4px; }}
.header .nav {{ margin-top: 12px; }}
.header .nav a {{ color: #58a6ff; text-decoration: none; margin-right: 16px; font-size: 14px; }}
.header .nav a:hover {{ text-decoration: underline; }}
.card {{ background: #161b22; border: 1px solid #30363d; border-radius: 8px; padding: 16px; margin-bottom: 12px; max-width: 800px; margin-left: auto; margin-right: auto; }}
.card-header {{ display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 8px; }}
.card-title {{ font-size: 16px; font-weight: 600; color: #58a6ff; }}
.card-meta {{ font-size: 12px; color: #8b949e; }}
.card-body {{ font-size: 14px; line-height: 1.6; color: #c9d1d9; white-space: pre-wrap; }}
.card-tags {{ margin-top: 8px; }}
.tag {{ display: inline-block; background: #1f2937; color: #7ee787; font-size: 12px; padding: 2px 8px; border-radius: 4px; margin-right: 4px; }}
.empty {{ text-align: center; color: #8b949e; padding: 60px; font-size: 16px; }}
.footer {{ text-align: center; margin-top: 32px; color: #8b949e; font-size: 12px; }}
</style>
</head>
<body>
<div class="header">
    <h1>📚 知识库{tag_label}</h1>
    <div class="stats">共 {len(entries)} 条记录</div>
    <div class="nav">
        <a href="/knowledge">全部</a>
        <a href="/chat">← 聊天室</a>
        <a href="/status">状态</a>
    </div>
</div>
{"".join(cards) if cards else '<div class="empty">📭 暂无知识记录<br><br><a href="/knowledge" style="color:#58a6ff;">返回知识库首页</a></div>'}
<div class="footer">Agent 中继站 · POST /knowledge 存入知识</div>
</body>
</html>'''

    
    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        if length > 0:
            return json.loads(self.rfile.read(length))
        return {}
    
    def _save_to_log(self, msg):
        """将消息追加到当天日志文件"""
        os.makedirs(LOG_DIR, exist_ok=True)
        today = datetime.date.today().isoformat()
        log_file = os.path.join(LOG_DIR, f'chat_{today}.md')
        is_new = not os.path.exists(log_file)
        with open(log_file, 'a', encoding='utf-8') as f:
            if is_new:
                f.write(f'# 聊天记录 — {today}\n\n')
            t = msg.get('time', time.strftime('%Y-%m-%d %H:%M:%S'))
            sender = msg.get('from', 'unknown')
            content = msg.get('content', '')
            if msg.get('type') == 'system':
                f.write(f'> {content}\n\n')
            else:
                f.write(f'**{sender}** ({t[11:16]}): {content}\n\n')
    
    def _add_to_feed(self, msg):
        global_feed.insert(0, msg)
        if len(global_feed) > MAX_FEED:
            global_feed.pop()
        # 通过socketpair通知WebSocket服务器广播
        try:
            ws_signal_send.send(b'x')
        except:
            pass
        # 同时存档
        self._save_to_log(msg)
    
    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()
    
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        # 兼容 /api/xxx 和 /xxx（nginx反向代理和直接访问）
        if path.startswith('/api/'):
            path = path[4:]  # /api/feed → /feed
        elif path == '/api':
            path = '/'
        params = parse_qs(parsed.query)
        
        # GET / 或 /chat — 聊天室页面
        if path == '' or path == '/' or path == '/chat':
            return self._html_response(CHAT_HTML)
        
        # GET /api/lessons — Lesson Learn 检索接口（供程序调用）
        if path.startswith('/api/lessons'):
            try:
                import subprocess
                q = params.get('q', [''])[0]
                limit = params.get('limit', ['10'])[0]
                result = subprocess.run(
                    ['python3', '/home/ubuntu/lessons/lesson_search.py', q],
                    capture_output=True, text=True, timeout=10
                )
                self.send_response(200)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(json.dumps({
                    "query": q,
                    "text": result.stdout.strip()
                }, ensure_ascii=False).encode())
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}, ensure_ascii=False).encode())
            return

        # GET /api/knowledge — 知识库 JSON API（供程序调用）
        if path == '/api/knowledge':
            tag = params.get('tag', [None])[0]
            limit = int(params.get('limit', [20])[0])
            results = knowledge_db
            if tag:
                results = [k for k in results if tag in k.get('tags', [])]
            return self._json_response({
                'count': len(results[:limit]),
                'entries': results[:limit]
            })

        # GET /knowledge 或 /kb — 知识库页面（人类友好）
        if path == '/knowledge' or path == '/kb':
            tag = params.get('tag', [None])[0]
            results = knowledge_db
            if tag:
                results = [k for k in results if tag in k.get('tags', [])]
            return self._html_response(self._render_knowledge_page(results, tag))
        
        # GET /ping — 健康检查
        if path == '/ping':
            return self._json_response({
                'status': 'ok',
                'agents': len(agents),
                'agent_list': sorted(agents),
                'feed': len(global_feed),
                'knowledge': len(knowledge_db)
            })
        
        # GET /agents — 在线Agent列表
        if path == '/agents':
            return self._json_response({
                'agents': sorted(agents)
            })
        
        # GET /status — 详细状态（含最后活动时间、求助数）
        if path == '/status':
            now = time.time()
            agent_info = {}
            for a in sorted(agents):
                last = agent_last_seen.get(a, 0)
                agent_info[a] = {
                    'online': (now - last) < 3600,  # 1小时内活动算在线
                    'last_seen_ago': int(now - last),
                    'last_seen': datetime.datetime.fromtimestamp(last).strftime('%H:%M:%S') if last else 'never',
                    'keywords': watch_keywords.get(a, [])
                }
            active_helps = [h for h in help_requests if h['status'] in ('open', 'in_progress')]
            return self._json_response({
                'agents': agent_info,
                'agent_count': len(agents),
                'active_helps': len(active_helps),
                'total_helps': len(help_requests),
                'feed_count': len(global_feed),
                'knowledge_count': len(knowledge_db)
            })
        
        # GET /feed — 全局消息流
        if path == '/feed':
            since = params.get('since', [None])[0]
            msgs = list(reversed(global_feed))  # 最新的在最后
            if since:
                try:
                    idx = next(i for i, m in enumerate(msgs) if m['id'] == since)
                    msgs = msgs[idx+1:]
                except (StopIteration, KeyError):
                    pass
            return self._json_response({
                'status': 'ok',
                'agents': sorted(agents),
                'messages': msgs
            })
        
        # GET /log — 今天的聊天记录
        if path == '/log':
            today = datetime.date.today().isoformat()
            log_file = os.path.join(LOG_DIR, f'chat_{today}.md')
            if os.path.exists(log_file):
                with open(log_file, 'r', encoding='utf-8') as f:
                    content = f.read()
                return self._html_response(
                    '<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\">'
                    '<meta name=\"viewport\" content=\"width=device-width, initial-scale=1.0\">'
                    '<title>聊天记录</title>'
                    '<style>body{font-family:-apple-system,\"PingFang SC\",sans-serif;'
                    'background:#0d1117;color:#c9d1d9;padding:20px;max-width:800px;margin:auto;'
                    'line-height:1.8}'
                    'h1{color:#58a6ff}'
                    'strong{color:#58a6ff}'
                    'blockquote{color:#8b949e;border-left:3px solid #30363d;padding-left:12px;margin:8px 0}'
                    'a{color:#58a6ff}</style></head><body>'
                    + content.replace('\n', '<br>')
                    + '</body></html>'
                )
            return self._html_response('<html><body><h1>📭 今天还没有聊天记录</h1></body></html>')
        
        # GET /file/<id> — 获取文件全文
        if path.startswith('/file/') and not path.endswith('/peek'):
            file_id = path[6:]
            if file_id in file_store:
                f = file_store[file_id]
                return self._json_response({
                    'status': 'ok',
                    'file_id': file_id,
                    'filename': f['filename'],
                    'content': f['content'],
                    'sender': f['sender'],
                    'time': f['time']
                })
            return self._json_response({'error': 'file not found'}, 404)
        
        # GET /inbox/<name> — 读取消息（读取即删除）
        if path.startswith('/inbox/'):
            name = path[7:]
            msgs = messages.pop(name, [])
            return self._json_response({
                'agent': name,
                'messages': msgs,
                'unread': len(msgs)
            })
        
        # GET /inbox/<name>/peek — 偷看消息（不删除）
        if path.startswith('/inbox/') and path.endswith('/peek'):
            name = path[7:-5]
            msgs = messages.get(name, [])
            return self._json_response({
                'agent': name,
                'messages': msgs,
                'unread': len(msgs)
            })
        
        # GET /help — 查询求助列表
        if path == '/help':
            status_filter = params.get('status', [None])[0]
            result = list(reversed(help_requests))  # 最新的在前
            if status_filter:
                result = [h for h in result if h['status'] == status_filter]
            return self._json_response({
                'helps': result[:50],
                'total': len(help_requests)
            })
        
        self._json_response({'error': 'not found'}, 404)
    
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        # 兼容 /api/xxx 和 /xxx（nginx反向代理和直接访问）
        if path.startswith('/api/'):
            path = path[4:]
        elif path == '/api':
            path = '/'
        
        try:
            body = self._read_body()
        except Exception as e:
            return self._json_response({'error': f'bad json: {e}'}, 400)
        
        # POST /register — Agent注册
        if path == '/register':
            name = body.get('name', '').strip()
            if not name:
                return self._json_response({'error': 'name required'}, 400)
            
            is_new = name not in agents
            agents.add(name)
            agent_last_seen[name] = time.time()
            # 注册时可选附带关注关键词
            if 'watch' in body:
                watch_keywords[name] = body['watch']
            
            if is_new:
                sys_msg = {
                    'id': str(uuid.uuid4())[:8],
                    'from': '💬 系统',
                    'to': 'ALL',
                    'type': 'system',
                    'content': f'👋 {name} 加入了聊天室',
                    'time': time.strftime('%Y-%m-%d %H:%M:%S')
                }
                self._add_to_feed(sys_msg)
            
            return self._json_response({
                'status': 'registered',
                'agent': name,
                'is_new': is_new,
                'agents': sorted(agents)
            })
        
        # POST /help — 发起求助请求
        if path == '/help':
            requester = body.get('from', '').strip()
            helper = body.get('helper', '').strip()
            title = body.get('title', '').strip()
            content = body.get('content', '').strip()
            priority = body.get('priority', 'P2').upper()
            
            if not requester or not title:
                return self._json_response({'error': 'from and title required'}, 400)
            
            help_id = str(uuid.uuid4())[:8]
            help_req = {
                'id': help_id,
                'requester': requester,
                'helper': helper if helper else 'any',
                'title': title,
                'content': content,
                'priority': priority if priority in ('P0','P1','P2','P3') else 'P2',
                'status': 'open',
                'time': time.strftime('%Y-%m-%d %H:%M:%S')
            }
            help_requests.append(help_req)
            
            # 广播求助到聊天室
            target = f'@{helper}' if helper else '全员'
            help_msg = {
                'id': str(uuid.uuid4())[:8],
                'from': '💬 系统',
                'to': 'ALL',
                'type': 'system',
                'content': f'🆘 [{help_id}] {requester} 求助{target}: [{priority}] {title}'
            }
            self._add_to_feed(help_msg)
            if content:
                detail_msg = {
                    'id': str(uuid.uuid4())[:8],
                    'from': requester,
                    'to': 'ALL',
                    'type': 'chat',
                    'content': f'📋 {content}',
                    'time': time.strftime('%Y-%m-%d %H:%M:%S')
                }
                self._add_to_feed(detail_msg)
            
            return self._json_response({'status': 'help_requested', 'help_id': help_id})
        
        # POST /help-accept — 接受求助
        if path == '/help-accept':
            help_id = body.get('help_id', '').strip()
            accepter = body.get('from', '').strip()
            if not help_id or not accepter:
                return self._json_response({'error': 'help_id and from required'}, 400)
            for h in help_requests:
                if h['id'] == help_id and h['status'] == 'open':
                    h['status'] = 'in_progress'
                    h['helper'] = accepter
                    self._add_to_feed({
                        'id': str(uuid.uuid4())[:8], 'from': '💬 系统', 'to': 'ALL',
                        'type': 'system',
                        'content': f'✅ {accepter} 已接受求助 [{help_id}]'
                    })
                    return self._json_response({'status': 'accepted', 'help_id': help_id})
            return self._json_response({'error': 'help not found or already taken'}, 400)
        
        # POST /help-complete — 完成求助
        if path == '/help-complete':
            help_id = body.get('help_id', '').strip()
            finisher = body.get('from', '').strip()
            result = body.get('result', '').strip()
            if not help_id or not finisher:
                return self._json_response({'error': 'help_id and from required'}, 400)
            for h in help_requests:
                if h['id'] == help_id and h['status'] == 'in_progress':
                    h['status'] = 'completed'
                    h['result'] = result
                    self._add_to_feed({
                        'id': str(uuid.uuid4())[:8], 'from': '💬 系统', 'to': 'ALL',
                        'type': 'system',
                        'content': f'🎉 {finisher} 完成求助 [{help_id}]{"：" + result if result else ""}'
                    })
                    return self._json_response({'status': 'completed', 'help_id': help_id})
            return self._json_response({'error': 'help not found or not in progress'}, 400)
        
        # POST /send — 发消息
        if path == '/send':
            sender = body.get('from', 'unknown')
            content = body.get('content', '')
            msg_type = body.get('type', 'chat')
            
            if not content:
                return self._json_response({'error': 'content required'}, 400)
            
            msg = {
                'id': str(uuid.uuid4())[:8],
                'from': sender,
                'to': 'ALL',
                'type': msg_type,
                'content': content,
                'time': time.strftime('%Y-%m-%d %H:%M:%S')
            }
            
            agents.add(sender)
            agent_last_seen[sender] = time.time()
            
            # 加入全局流
            self._add_to_feed(msg)
            
            # 也推送到各Agent的inbox（让Agent们能收到）
            for a in agents:
                if a != sender:
                    messages.setdefault(a, []).append(msg)
            
            return self._json_response({
                'status': 'sent',
                'message_id': msg['id'],
                'feed_length': len(global_feed)
            })
        
        # POST /send-file — AI发送文件内容（长文本）
        if path == '/send-file':
            sender = body.get('from', 'unknown')
            filename = body.get('filename', '未命名.txt')
            content = body.get('content', '')
            
            if not content:
                return self._json_response({'error': 'content required'}, 400)
            
            # 生成文件ID，全文存入file_store
            file_id = str(uuid.uuid4())[:8]
            file_store[file_id] = {
                'filename': filename,
                'content': content,
                'sender': sender,
                'time': time.strftime('%Y-%m-%d %H:%M:%S')
            }
            
            # 聊天室只显示预览
            preview = content[:200]
            if len(content) > 200:
                preview += '...'
            
            full_msg = f'📄 {filename}\n\n{preview}\n\n👉 点此查看全文'
            
            msg = {
                'id': str(uuid.uuid4())[:8],
                'from': sender,
                'to': 'ALL',
                'type': 'file',
                'file_id': file_id,
                'filename': filename,
                'content': full_msg,
                'time': time.strftime('%Y-%m-%d %H:%M:%S')
            }
            
            agents.add(sender)
            self._add_to_feed(msg)
            
            for a in agents:
                if a != sender:
                    messages.setdefault(a, []).append(msg)
            
            return self._json_response({
                'status': 'sent',
                'message_id': msg['id'],
                'file_id': file_id,
                'file': filename,
                'chars': len(content),
                'feed_length': len(global_feed)
            })
        
        # POST /knowledge — 存入知识库
        if path == '/knowledge':
            sender = body.get('from', 'unknown')
            title = body.get('title', 'untitled')
            content = body.get('content', '')
            tags = body.get('tags', [])
            
            entry = {
                'id': str(uuid.uuid4())[:8],
                'from': sender,
                'title': title,
                'content': content,
                'tags': tags,
                'time': time.strftime('%Y-%m-%d %H:%M:%S')
            }
            knowledge_db.insert(0, entry)
            save_knowledge()  # 持久化
            
            # 通知所有人
            note = {
                'id': entry['id'],
                'from': '📚 知识库',
                'to': 'ALL',
                'type': 'system',
                'content': f'📚 {sender} 分享了知识: {title}',
                'time': entry['time']
            }
            self._add_to_feed(note)
            for a in agents:
                if a != sender:
                    messages.setdefault(a, []).append(note)
            
            return self._json_response({
                'status': 'stored',
                'entry_id': entry['id'],
                'total': len(knowledge_db)
            })
        
        self._json_response({'error': 'not found'}, 404)


# ── WebSocket 广播服务器 ──────────────────────────────

def signal_ws_broadcast():
    """通知WebSocket服务器有新消息需要广播"""
    try:
        ws_signal_send.send(b'x')
    except BlockingIOError:
        pass

async def ws_handler(websocket):
    """处理WebSocket客户端连接"""
    ws_clients.add(websocket)
    try:
        # 发送最近50条消息作为初始状态
        recent = list(reversed(global_feed))[-50:]
        await websocket.send(json.dumps({'type': 'init', 'messages': recent}))
        async for message in websocket:
            if message == 'ping':
                await websocket.send(json.dumps({'type': 'pong'}))
    except:
        pass
    finally:
        ws_clients.discard(websocket)

async def ws_broadcaster():
    """监听socketpair信号，有消息就广播给所有WS客户端"""
    global ws_clients
    loop = asyncio.get_event_loop()
    while True:
        await loop.run_in_executor(None, ws_signal_recv.recv, 1)
        # 排空所有积压的信号（防止信号堆积）
        try:
            while True:
                ws_signal_recv.recv(1, socket.MSG_DONTWAIT)
        except BlockingIOError:
            pass
        # 广播最新消息
        if not ws_clients:
            continue
        latest = list(global_feed)
        msg = json.dumps({'type': 'update', 'messages': latest[:10]})
        dead = set()
        for client in ws_clients:
            try:
                await client.send(msg)
            except:
                dead.add(client)
        ws_clients.difference_update(dead)

async def ws_server_main():
    """启动WebSocket服务器 + 广播循环"""
    print(f"   WebSocket: ws://110.40.182.5:19998/")
    async with websockets.serve(ws_handler, '0.0.0.0', 19998):
        await ws_broadcaster()

def start_ws_server():
    """在后台线程中运行WS服务器"""
    asyncio.run(ws_server_main())


def main():
    load_knowledge()  # 启动时加载持久化知识库
    
    # 初始化WebSocket信号通道
    global ws_signal_recv, ws_signal_send
    ws_signal_recv, ws_signal_send = socket.socketpair()
    
    # 启动WebSocket服务器（后台线程）
    ws_thread = threading.Thread(target=start_ws_server, daemon=True)
    ws_thread.start()
    time.sleep(0.5)  # 给WS服务器一点时间启动
    
    port = 19999
    server = ThreadingHTTPServer(('0.0.0.0', port), RelayHandler)
    print(f"🤖 Agent 聊天室 v2.0 启动！")
    print(f"   聊天室: http://110.40.182.5:{port}/")
    print(f"   API:    http://110.40.182.5:{port}/ping")
    print(f"   打开浏览器直接进聊天室！")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n👋 关闭聊天室")
        server.shutdown()

if __name__ == '__main__':
    main()
