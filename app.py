import os
import sqlite3
from datetime import datetime, timezone
from flask import Flask, request, jsonify, send_from_directory, render_template_string
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
DB_PATH = os.path.join(BASE_DIR, "music_platform.db")

os.makedirs(UPLOAD_DIR, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50MB 上傳上限


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS tracks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        artist_or_source TEXT DEFAULT 'AI / 創作者',
        source_type TEXT DEFAULT 'uploaded',
        file_url TEXT,
        synth_preset TEXT,
        bpm INTEGER DEFAULT 90,
        context_hint TEXT DEFAULT '日常',
        play_count INTEGER DEFAULT 0,
        skip_count INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT UNIQUE NOT NULL,
        category TEXT DEFAULT '情緒/曲風'
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS track_tags (
        track_id INTEGER NOT NULL,
        tag_id INTEGER NOT NULL,
        weight REAL DEFAULT 1.0,
        votes INTEGER DEFAULT 1,
        PRIMARY KEY (track_id, tag_id),
        FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE,
        FOREIGN KEY (tag_id) REFERENCES tags(id) ON DELETE CASCADE
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS feedbacks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        track_id INTEGER NOT NULL,
        tag_name TEXT,
        action TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
    )
    """)

    default_tags = [
        ("熱血", "情緒"),
        ("放鬆", "情緒"),
        ("爵士樂", "曲風"),
        ("自然森林聲", "環境音"),
        ("工作專注", "情境"),
        ("睡前助眠", "情境"),
    ]
    for name, cat in default_tags:
        cur.execute("INSERT OR IGNORE INTO tags (name, category) VALUES (?, ?)", (name, cat))

    cur.execute("SELECT COUNT(*) AS cnt FROM tracks")
    if cur.fetchone()["cnt"] == 0:
        now = utc_now_iso()
        seed_tracks = [
            ("晨曦林間微風與鳥鳴", "自然聲景收集器", "collected", None, "forest", 65, "睡前助眠", ["自然森林聲", "放鬆", "睡前助眠"]),
            ("午夜雨滴與暖色電鋼琴", "AI 減壓生成原型", "synth_demo", None, "jazz_chill", 78, "工作專注", ["爵士樂", "放鬆", "工作專注"]),
            ("破曉衝刺合成器脈動", "AI 動態曲庫", "synth_demo", None, "energetic", 132, "運動熱血", ["熱血"]),
            ("深山溪流與低頻冥想音", "自然聲景收集器", "collected", None, "forest", 60, "瑜伽冥想", ["自然森林聲", "放鬆"]),
            ("復古薩克斯風與慢拍鼓組", "AI 風格轉換", "synth_demo", None, "jazz_chill", 86, "午後放鬆", ["爵士樂", "放鬆"]),
            ("極限賽道銅管與節奏鼓點", "AI 動態曲庫", "synth_demo", None, "energetic", 140, "專注衝刺", ["熱血", "工作專注"]),
        ]
        for title, src_name, src_type, f_url, preset, bpm, ctx, tag_list in seed_tracks:
            cur.execute("""
                INSERT INTO tracks (title, artist_or_source, source_type, file_url, synth_preset, bpm, context_hint, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (title, src_name, src_type, f_url, preset, bpm, ctx, now))
            track_id = cur.lastrowid
            for t_name in tag_list:
                cur.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (t_name,))
                cur.execute("SELECT id FROM tags WHERE name = ?", (t_name,))
                tag_id = cur.fetchone()["id"]
                cur.execute("""
                    INSERT OR REPLACE INTO track_tags (track_id, tag_id, weight, votes)
                    VALUES (?, ?, 1.5, 2)
                """, (track_id, tag_id))

    conn.commit()
    conn.close()


def attach_tags_to_tracks(conn, track_rows):
    result = []
    for row in track_rows:
        t_dict = dict(row)
        cur = conn.cursor()
        cur.execute("""
            SELECT tg.id, tg.name, tt.weight, tt.votes
            FROM track_tags tt
            JOIN tags tg ON tt.tag_id = tg.id
            WHERE tt.track_id = ? AND tt.weight > 0.1
            ORDER BY tt.weight DESC, tg.name ASC
        """, (row["id"],))
        t_dict["tags"] = [dict(r) for r in cur.fetchall()]
        result.append(t_dict)
    return result


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


@app.route("/uploads/<path:filename>")
def serve_upload(filename):
    safe = secure_filename(filename)
    return send_from_directory(UPLOAD_DIR, safe)


@app.route("/api/tracks", methods=["GET"])
def list_tracks():
    tag_filter = request.args.get("tag", "").strip()
    conn = get_db()
    cur = conn.cursor()
    if tag_filter and tag_filter != "全部":
        cur.execute("""
            SELECT tr.*, tt.weight AS match_weight
            FROM tracks tr
            JOIN track_tags tt ON tr.id = tt.track_id
            JOIN tags tg ON tt.tag_id = tg.id
            WHERE tg.name = ? AND tt.weight > 0.1
            ORDER BY tt.weight DESC, tr.play_count ASC, tr.id DESC
        """, (tag_filter,))
    else:
        cur.execute("SELECT tr.*, 1.0 AS match_weight FROM tracks tr ORDER BY tr.id DESC")

    tracks = attach_tags_to_tracks(conn, cur.fetchall())
    cur.execute("SELECT id, name, category FROM tags ORDER BY name ASC")
    tags = [dict(r) for r in cur.fetchall()]
    conn.close()
    return jsonify({"tracks": tracks, "tags": tags})


@app.route("/api/tracks/upload", methods=["POST"])
def upload_track():
    title = (request.form.get("title") or "").strip()
    artist_or_source = (request.form.get("artist_or_source") or "使用者上傳").strip()
    try:
        bpm = int(request.form.get("bpm") or 90)
    except ValueError:
        bpm = 90
    context_hint = (request.form.get("context_hint") or "自訂").strip()
    raw_tags = request.form.get("tags") or ""
    tag_names = [t.strip() for t in raw_tags.split(",") if t.strip()]

    if not title:
        return jsonify({"error": "請輸入曲目名稱"}), 400

    file_url = None
    synth_preset = request.form.get("synth_preset") or "jazz_chill"
    audio_file = request.files.get("audio_file")
    now = utc_now_iso()
    if audio_file and audio_file.filename:
        cleaned = secure_filename(audio_file.filename) or "audio_file"
        safe_name = f"{int(datetime.now(timezone.utc).timestamp())}_{cleaned}"
        save_path = os.path.join(UPLOAD_DIR, safe_name)
        audio_file.save(save_path)
        file_url = f"/uploads/{safe_name}"
        synth_preset = None

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO tracks (title, artist_or_source, source_type, file_url, synth_preset, bpm, context_hint, created_at)
        VALUES (?, ?, 'uploaded', ?, ?, ?, ?, ?)
    """, (title, artist_or_source, file_url, synth_preset, bpm, context_hint, now))
    track_id = cur.lastrowid

    for t_name in tag_names:
        cur.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (t_name,))
        cur.execute("SELECT id FROM tags WHERE name = ?", (t_name,))
        tag_id = cur.fetchone()["id"]
        cur.execute("""
            INSERT OR REPLACE INTO track_tags (track_id, tag_id, weight, votes)
            VALUES (?, ?, 1.5, 1)
        """, (track_id, tag_id))

    conn.commit()
    conn.close()
    return jsonify({"message": "上傳成功", "track_id": track_id}), 201


@app.route("/api/tracks/auto-collect", methods=["POST"])
def auto_collect_tracks():
    data = request.get_json(silent=True) or {}
    focus_tag = (data.get("focus_tag") or "放鬆").strip()
    ts = int(datetime.now(timezone.utc).timestamp())
    now = utc_now_iso()

    collected_samples = [
        {
            "title": f"自動收集｜{focus_tag}靈感律動 #{ts % 1000}",
            "artist_or_source": "自動收集管線（CC / AI 示範）",
            "source_type": "collected",
            "synth_preset": "energetic" if focus_tag == "熱血" else ("forest" if "森林" in focus_tag else "jazz_chill"),
            "bpm": 128 if focus_tag == "熱血" else 72,
            "context_hint": "自動收集",
            "tags": [focus_tag, "工作專注"] if focus_tag != "工作專注" else [focus_tag, "放鬆"],
        }
    ]

    conn = get_db()
    cur = conn.cursor()
    created_ids = []
    for item in collected_samples:
        cur.execute("""
            INSERT INTO tracks (title, artist_or_source, source_type, file_url, synth_preset, bpm, context_hint, created_at)
            VALUES (?, ?, ?, NULL, ?, ?, ?, ?)
        """, (item["title"], item["artist_or_source"], item["source_type"], item["synth_preset"], item["bpm"], item["context_hint"], now))
        tid = cur.lastrowid
        created_ids.append(tid)
        for t_name in item["tags"]:
            cur.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (t_name,))
            cur.execute("SELECT id FROM tags WHERE name = ?", (t_name,))
            tag_id = cur.fetchone()["id"]
            cur.execute("""
                INSERT OR REPLACE INTO track_tags (track_id, tag_id, weight, votes)
                VALUES (?, ?, 1.2, 1)
            """, (tid, tag_id))

    conn.commit()
    conn.close()
    return jsonify({"message": f"已自動收集 {len(created_ids)} 首「{focus_tag}」相關曲目", "ids": created_ids}), 201


@app.route("/api/feedback", methods=["POST"])
def submit_feedback():
    data = request.get_json(silent=True) or {}
    track_id = data.get("track_id")
    action = data.get("action")
    tag_name = (data.get("tag_name") or "").strip()
    active_tag = (data.get("active_tag") or "").strip()

    if not track_id or not action:
        return jsonify({"error": "缺少 track_id 或 action"}), 400

    conn = get_db()
    cur = conn.cursor()
    now = utc_now_iso()

    cur.execute("SELECT id FROM tracks WHERE id = ?", (track_id,))
    if not cur.fetchone():
        conn.close()
        return jsonify({"error": "找不到指定曲目"}), 404

    if action in ("add_tag", "upvote_tag") and tag_name:
        cur.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag_name,))
        cur.execute("SELECT id FROM tags WHERE name = ?", (tag_name,))
        tag_id = cur.fetchone()["id"]
        cur.execute("SELECT weight, votes FROM track_tags WHERE track_id = ? AND tag_id = ?", (track_id, tag_id))
        row = cur.fetchone()
        if row:
            new_weight = round(max(0.2, row["weight"] + 0.5), 2)
            new_votes = row["votes"] + 1
            cur.execute("UPDATE track_tags SET weight = ?, votes = ? WHERE track_id = ? AND tag_id = ?",
                        (new_weight, new_votes, track_id, tag_id))
        else:
            cur.execute("INSERT INTO track_tags (track_id, tag_id, weight, votes) VALUES (?, ?, 1.5, 1)",
                        (track_id, tag_id))

    elif action == "remove_tag" and tag_name:
        cur.execute("SELECT id FROM tags WHERE name = ?", (tag_name,))
        t_row = cur.fetchone()
        if t_row:
            tag_id = t_row["id"]
            cur.execute("SELECT weight, votes FROM track_tags WHERE track_id = ? AND tag_id = ?", (track_id, tag_id))
            row = cur.fetchone()
            if row:
                new_weight = round(row["weight"] - 0.8, 2)
                if new_weight <= 0.1:
                    cur.execute("DELETE FROM track_tags WHERE track_id = ? AND tag_id = ?", (track_id, tag_id))
                else:
                    cur.execute("UPDATE track_tags SET weight = ?, votes = ? WHERE track_id = ? AND tag_id = ?",
                                (new_weight, row["votes"] + 1, track_id, tag_id))

    elif action == "like":
        if active_tag and active_tag != "全部":
            cur.execute("""
                UPDATE track_tags SET weight = ROUND(weight + 0.3, 2), votes = votes + 1
                WHERE track_id = ? AND tag_id = (SELECT id FROM tags WHERE name = ?)
            """, (track_id, active_tag))

    elif action == "skip":
        cur.execute("UPDATE tracks SET skip_count = skip_count + 1 WHERE id = ?", (track_id,))
        if active_tag and active_tag != "全部":
            cur.execute("""
                UPDATE track_tags SET weight = ROUND(MAX(0.2, weight - 0.35), 2)
                WHERE track_id = ? AND tag_id = (SELECT id FROM tags WHERE name = ?)
            """, (track_id, active_tag))

    elif action == "played":
        cur.execute("UPDATE tracks SET play_count = play_count + 1 WHERE id = ?", (track_id,))

    cur.execute("""
        INSERT INTO feedbacks (track_id, tag_name, action, created_at)
        VALUES (?, ?, ?, ?)
    """, (track_id, tag_name or active_tag, action, now))

    conn.commit()
    conn.close()
    return jsonify({"message": "反饋已更新"})


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AI 標籤音樂與情緒減壓平台（原型）</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }
    .container { max-width: 1080px; margin: 0 auto; padding: 24px; }
    h1 { margin: 0 0 6px; font-size: 1.6rem; color: #38bdf8; }
    .subtitle { color: #94a3b8; font-size: 0.92rem; margin-bottom: 20px; }
    .grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 20px; }
    @media (max-width: 820px) { .grid { grid-template-columns: 1fr; } }
    .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 18px; margin-bottom: 16px; }
    .tag-bar { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; }
    .tag-btn { background: #0f172a; color: #cbd5e1; border: 1px solid #475569; padding: 6px 12px; border-radius: 999px; cursor: pointer; font-size: 0.88rem; }
    .tag-btn.active { background: #0284c7; border-color: #38bdf8; color: #fff; font-weight: 600; }
    .track-item { background: #0f172a; border: 1px solid #334155; border-radius: 10px; padding: 12px; margin-bottom: 10px; }
    .track-item.playing { border-color: #38bdf8; box-shadow: 0 0 0 1px #38bdf8; }
    .pill { display: inline-flex; align-items: center; gap: 4px; background: #1e293b; border: 1px solid #475569; border-radius: 999px; padding: 2px 8px; font-size: 0.78rem; margin: 4px 4px 0 0; }
    .pill button { background: none; border: none; color: #94a3b8; cursor: pointer; padding: 0 2px; font-size: 0.78rem; }
    .pill button:hover { color: #f87171; }
    input, select, button.action { padding: 8px 10px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; font-size: 0.88rem; }
    button.action { background: #0284c7; border-color: #0284c7; cursor: pointer; font-weight: 600; }
    button.action:hover { background: #0369a1; }
    button.secondary { background: #334155; border-color: #475569; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 10px; }
    .small { font-size: 0.8rem; color: #94a3b8; }
  </style>
</head>
<body>
  <div class="container">
    <h1>AI 標籤音樂與情緒減壓平台（原型）</h1>
    <div class="subtitle">依標籤自動接續播放 · 用戶反饋動態修正標籤權重 · 音樂上傳與自動收集</div>

    <div class="card">
      <strong>1. 選擇當下想要的音樂類型／情境（系統將依相同標籤自動往下播放）</strong>
      <div id="tagBar" class="tag-bar"></div>

      <div id="nowPlayingBox" class="track-item playing" style="margin-top:12px;">
        <div class="small">目前播放中</div>
        <div id="npTitle" style="font-size:1.1rem; font-weight:700; margin:4px 0;">尚未開始播放</div>
        <div id="npMeta" class="small">請從下方歌單點選播放，或直接按「自動播放此標籤歌單」</div>
        <div class="row" style="margin-top:10px;">
          <button class="action" onclick="startQueueFromTop()">播放此標籤歌單</button>
          <button class="action secondary" onclick="playNextInQueue()">下一首（自動續播）</button>
          <button class="action secondary" onclick="sendFeedback('like')">按讚加權 (+)</button>
          <button class="action secondary" onclick="sendFeedback('skip')">跳過降權 (-)</button>
        </div>
        <audio id="audioPlayer" controls style="width:100%; margin-top:8px; display:none;"></audio>
      </div>
    </div>

    <div class="grid">
      <div>
        <div class="card">
          <strong>2. 標籤歌單與反饋修正</strong>
          <div id="trackList" style="margin-top:12px;"></div>
        </div>
      </div>

      <div>
        <div class="card">
          <strong>3. 上傳音樂並設定標籤</strong>
          <form id="uploadForm" onsubmit="handleUpload(event)" style="margin-top:10px;">
            <div class="row">
              <input type="text" id="upTitle" placeholder="曲目名稱（必填）" required style="flex:1;" />
              <input type="number" id="upBpm" value="85" min="40" max="200" style="width:85px;" title="BPM" />
            </div>
            <div class="row">
              <input type="text" id="upSource" placeholder="創作者／來源" value="本地上傳" style="flex:1;" />
              <select id="upPreset">
                <option value="jazz_chill">合成示範：放鬆爵士</option>
                <option value="forest">合成示範：自然森林</option>
                <option value="energetic">合成示範：熱血節奏</option>
              </select>
            </div>
            <div class="row">
              <input type="text" id="upTags" placeholder="標籤（以逗號分隔，如：放鬆, 自然森林聲）" value="放鬆, 爵士樂" style="width:100%;" />
            </div>
            <div class="row">
              <input type="file" id="upFile" accept="audio/*" />
            </div>
            <button type="submit" class="action">新增曲目</button>
          </form>
        </div>

        <div class="card">
          <strong>4. 自動收集音源（示範）</strong>
          <p class="small">依目前選擇或指定的標籤，自動匯入合法開放授權／AI 生成示範曲目。</p>
          <div class="row">
            <select id="collectTag" style="flex:1;">
              <option value="放鬆">放鬆</option>
              <option value="熱血">熱血</option>
              <option value="爵士樂">爵士樂</option>
              <option value="自然森林聲">自然森林聲</option>
              <option value="工作專注">工作專注</option>
              <option value="睡前助眠">睡前助眠</option>
            </select>
            <button class="action" onclick="handleAutoCollect()">一鍵自動收集</button>
          </div>
          <div id="statusMsg" class="small" style="color:#38bdf8;"></div>
        </div>
      </div>
    </div>
  </div>

  <script>
    let currentTag = "全部";
    let tracks = [];
    let queue = [];
    let currentIndex = -1;
    let synthTimer = null;
    let audioCtx = null;

    function escapeHtml(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    init_db_on_import = true;

    async function loadData(tag = currentTag) {
      currentTag = tag;
      const res = await fetch(`/api/tracks?tag=${encodeURIComponent(tag)}`);
      const data = await res.json();
      tracks = data.tracks;
      queue = tracks.map(t => t.id);
      renderTags(data.tags);
      renderTracks();
    }

    function renderTags(tags) {
      const bar = document.getElementById("tagBar");
      const allNames = ["全部", ...tags.map(t => t.name)];
      bar.innerHTML = "";
      allNames.forEach(name => {
        const btn = document.createElement("button");
        btn.className = "tag-btn" + (name === currentTag ? " active" : "");
        btn.textContent = name;
        btn.onclick = () => loadData(name);
        bar.appendChild(btn);
      });
    }

    function renderTracks() {
      const list = document.getElementById("trackList");
      if (!tracks.length) {
        list.innerHTML = `<div class="small">此標籤目前尚無曲目，可嘗試「一鍵自動收集」或上傳新曲目。</div>`;
        return;
      }
      const activeId = queue[currentIndex];
      list.innerHTML = tracks.map(tr => {
        const pills = tr.tags.map(tg => {
          const safeTag = escapeHtml(tg.name);
          const jsTag = JSON.stringify(tg.name);
          return `
            <span class="pill">
              ${safeTag} (${escapeHtml(tg.weight)})
              <button title="投票確認此標籤" onclick='feedbackTag(${tr.id}, ${jsTag}, "upvote_tag")'>▲</button>
              <button title="移除或降低此標籤" onclick='feedbackTag(${tr.id}, ${jsTag}, "remove_tag")'>×</button>
            </span>
          `;
        }).join("");

        return `
          <div class="track-item ${tr.id === activeId ? "playing" : ""}">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
              <div>
                <strong>${escapeHtml(tr.title)}</strong>
                <span class="small">· ${escapeHtml(tr.bpm)} BPM · ${escapeHtml(tr.artist_or_source)}</span>
              </div>
              <button class="action" onclick="playTrackById(${tr.id})">播放</button>
            </div>
            <div>${pills}</div>
            <div class="row" style="margin-top:8px; margin-bottom:0;">
              <input type="text" id="addTagInput_${tr.id}" placeholder="新增標籤（如：放鬆）" style="width:150px; padding:4px 8px; font-size:0.8rem;" />
              <button class="action secondary" style="padding:4px 10px; font-size:0.8rem;" onclick="addNewTag(${tr.id})">+ 新增標籤</button>
            </div>
          </div>
        `;
      }).join("");
    }

    function stopSynth() {
      if (synthTimer) {
        clearInterval(synthTimer);
        synthTimer = null;
      }
    }

    function playSynthPreset(preset, bpm) {
      stopSynth();
      const audioEl = document.getElementById("audioPlayer");
      audioEl.pause();
      audioEl.style.display = "none";

      if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const stepMs = Math.max(250, Math.round((60 / (bpm || 80)) * 1000));
      const scales = {
        forest: [261.63, 329.63, 392.00, 493.88, 523.25],
        jazz_chill: [220.00, 261.63, 329.63, 392.00, 440.00],
        energetic: [196.00, 293.66, 392.00, 440.00, 587.33],
      };
      const notes = scales[preset] || scales.jazz_chill;
      let idx = 0;

      const triggerNote = () => {
        if (!audioCtx) return;
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = preset === "energetic" ? "sawtooth" : (preset === "forest" ? "sine" : "triangle");
        osc.frequency.value = notes[idx % notes.length];
        gain.gain.setValueAtTime(0.04, audioCtx.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.0008, audioCtx.currentTime + (stepMs / 1000) * 0.9);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start();
        osc.stop(audioCtx.currentTime + (stepMs / 1000) * 0.95);
        idx++;
      };

      triggerNote();
      synthTimer = setInterval(triggerNote, stepMs);
    }

    async function playTrackById(id) {
      const idx = queue.indexOf(id);
      if (idx !== -1) currentIndex = idx;
      const tr = tracks.find(t => t.id === id);
      if (!tr) return;

      document.getElementById("npTitle").textContent = tr.title;
      document.getElementById("npMeta").textContent =
        `標籤：${tr.tags.map(t => t.name).join("、") || "無"} | ${tr.bpm} BPM | 情境：${tr.context_hint}`;

      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: tr.id, action: "played", active_tag: currentTag })
      });

      const audioEl = document.getElementById("audioPlayer");
      if (tr.file_url) {
        stopSynth();
        audioEl.style.display = "block";
        audioEl.src = tr.file_url;
        audioEl.onended = () => playNextInQueue();
        audioEl.play().catch(() => {});
      } else {
        playSynthPreset(tr.synth_preset, tr.bpm);
      }
      renderTracks();
    }

    function startQueueFromTop() {
      if (!queue.length) return;
      currentIndex = 0;
      playTrackById(queue[0]);
    }

    function playNextInQueue() {
      if (!queue.length) return;
      currentIndex = (currentIndex + 1) % queue.length;
      playTrackById(queue[currentIndex]);
    }

    async function feedbackTag(trackId, tagName, action) {
      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: trackId, tag_name: tagName, action, active_tag: currentTag })
      });
      await loadData(currentTag);
    }

    async function addNewTag(trackId) {
      const input = document.getElementById(`addTagInput_${trackId}`);
      const tagName = (input.value || "").trim();
      if (!tagName) return;
      await feedbackTag(trackId, tagName, "add_tag");
      input.value = "";
    }

    async function sendFeedback(action) {
      const activeId = queue[currentIndex];
      if (!activeId) return;
      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: activeId, action, active_tag: currentTag })
      });
      if (action === "skip") {
        playNextInQueue();
      }
      await loadData(currentTag);
    }

    async function handleUpload(e) {
      e.preventDefault();
      const fd = new FormData();
      fd.append("title", document.getElementById("upTitle").value);
      fd.append("bpm", document.getElementById("upBpm").value);
      fd.append("artist_or_source", document.getElementById("upSource").value);
      fd.append("synth_preset", document.getElementById("upPreset").value);
      fd.append("tags", document.getElementById("upTags").value);
      const fileInput = document.getElementById("upFile");
      if (fileInput.files[0]) fd.append("audio_file", fileInput.files[0]);

      const res = await fetch("/api/tracks/upload", { method: "POST", body: fd });
      if (res.ok) {
        document.getElementById("upTitle").value = "";
        fileInput.value = "";
        document.getElementById("statusMsg").textContent = "曲目已新增！";
        await loadData(currentTag);
      }
    }

    async function handleAutoCollect() {
      const focusTag = document.getElementById("collectTag").value;
      const res = await fetch("/api/tracks/auto-collect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ focus_tag: focusTag })
      });
      const data = await res.json();
      document.getElementById("statusMsg").textContent = data.message;
      await loadData(currentTag);
    }

    loadData("全部");
  </script>
</body>
</html>
"""

init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
