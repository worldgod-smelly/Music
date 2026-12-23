import os
import re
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
        artist_or_source TEXT DEFAULT '使用者新增',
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


def extract_youtube_video_id(raw_url: str):
    url = (raw_url or "").strip()
    if not url:
        return None
    patterns = [
        r"(?:youtube\.com/watch\?.*v=|youtu\.be/|youtube\.com/embed/|youtube\.com/shorts/)([A-Za-z0-9_-]{6,})",
    ]
    for pat in patterns:
        m = re.search(pat, url)
        if m:
            return m.group(1)
    return None


def normalize_external_url(raw_url: str):
    url = (raw_url or "").strip()
    if not url:
        return None
    if url.startswith(("http://", "https://")):
        return url
    return None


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


@app.route("/api/tracks/<int:track_id>", methods=["DELETE"])
def delete_track(track_id):
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT file_url, source_type FROM tracks WHERE id = ?", (track_id,))
    row = cur.fetchone()
    if not row:
        conn.close()
        return jsonify({"error": "找不到指定曲目"}), 404

    if row["source_type"] == "uploaded" and row["file_url"] and row["file_url"].startswith("/uploads/"):
        fname = secure_filename(row["file_url"].replace("/uploads/", "", 1))
        fpath = os.path.join(UPLOAD_DIR, fname)
        if fname and os.path.isfile(fpath):
            try:
                os.remove(fpath)
            except OSError:
                pass

    cur.execute("DELETE FROM track_tags WHERE track_id = ?", (track_id,))
    cur.execute("DELETE FROM feedbacks WHERE track_id = ?", (track_id,))
    cur.execute("DELETE FROM tracks WHERE id = ?", (track_id,))
    conn.commit()
    conn.close()
    return jsonify({"message": "曲目已刪除"})


@app.route("/api/tracks/collect-by-tag", methods=["POST"])
def collect_by_tag():
    data = request.get_json(silent=True) or {}
    focus_tag = (data.get("focus_tag") or "").strip()
    if not focus_tag:
        return jsonify({"error": "請選擇標籤"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT tr.*, tt.weight AS tag_weight
        FROM tracks tr
        JOIN track_tags tt ON tr.id = tt.track_id
        JOIN tags tg ON tt.tag_id = tg.id
        WHERE tg.name = ? AND tt.weight > 0.1
        ORDER BY tt.weight DESC, tr.id DESC
    """, (focus_tag,))
    matched = attach_tags_to_tracks(conn, cur.fetchall())
    conn.close()
    return jsonify({"tag": focus_tag, "tracks": matched})


@app.route("/api/tracks/upload", methods=["POST"])
def upload_track():
    title = (request.form.get("title") or "").strip()
    artist_or_source = (request.form.get("artist_or_source") or "使用者新增").strip()
    try:
        bpm = int(request.form.get("bpm") or 90)
    except ValueError:
        bpm = 90
    context_hint = (request.form.get("context_hint") or "自訂").strip()
    raw_tags = request.form.get("tags") or ""
    tag_names = [t.strip() for t in raw_tags.split(",") if t.strip()]
    external_url_raw = request.form.get("external_url") or ""

    if not title:
        return jsonify({"error": "請輸入曲目名稱"}), 400

    external_url = normalize_external_url(external_url_raw)
    if external_url_raw.strip() and not external_url:
        return jsonify({"error": "外部連結需以 http:// 或 https:// 開頭"}), 400

    file_url = None
    source_type = "uploaded"
    synth_preset = request.form.get("synth_preset") or "jazz_chill"
    audio_file = request.files.get("audio_file")
    now = utc_now_iso()

    yt_id = extract_youtube_video_id(external_url) if external_url else None
    if yt_id:
        file_url = f"https://www.youtube.com/embed/{yt_id}?autoplay=1&rel=0"
        source_type = "youtube"
        synth_preset = None
    elif external_url:
        file_url = external_url
        source_type = "external_link"
        synth_preset = None
    elif audio_file and audio_file.filename:
        cleaned = secure_filename(audio_file.filename) or "audio_file"
        safe_name = f"{int(datetime.now(timezone.utc).timestamp())}_{cleaned}"
        save_path = os.path.join(UPLOAD_DIR, safe_name)
        audio_file.save(save_path)
        file_url = f"/uploads/{safe_name}"
        source_type = "uploaded"
        synth_preset = None
    else:
        source_type = "synth_demo"

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO tracks (title, artist_or_source, source_type, file_url, synth_preset, bpm, context_hint, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (title, artist_or_source, source_type, file_url, synth_preset, bpm, context_hint, now))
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
    return jsonify({"message": "曲目已新增", "track_id": track_id}), 201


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
<html lang="zh-Hant" data-theme="dark">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>個人歌單與標籤音樂平台</title>
  <style>
    :root, [data-theme="dark"] {
      --bg: #0f172a;
      --card: #1e293b;
      --surface: #0f172a;
      --text: #e2e8f0;
      --heading: #38bdf8;
      --muted: #94a3b8;
      --border: #334155;
      --border-soft: #475569;
      --accent: #0284c7;
      --accent-hover: #0369a1;
      --secondary: #334155;
      --secondary-hover: #475569;
      --danger: #f87171;
      --btn-text: #ffffff;
    }

    [data-theme="light"] {
      --bg: #f8fafc;
      --card: #ffffff;
      --surface: #f1f5f9;
      --text: #0f172a;
      --heading: #0369a1;
      --muted: #475569;
      --border: #cbd5e1;
      --border-soft: #94a3b8;
      --accent: #0284c7;
      --accent-hover: #0369a1;
      --secondary: #e2e8f0;
      --secondary-hover: #cbd5e1;
      --danger: #dc2626;
      --btn-text: #ffffff;
    }

    * { box-sizing: border-box; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      margin: 0;
      background: var(--bg);
      color: var(--text);
      transition: background 0.2s ease, color 0.2s ease;
    }
    .container { max-width: 1080px; margin: 0 auto; padding: 24px 20px 40px; }
    .topbar {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 20px;
    }
    h1 { margin: 0 0 4px; font-size: 1.55rem; color: var(--heading); }
    .subtitle { color: var(--muted); font-size: 0.9rem; }
    .grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 18px; }
    @media (max-width: 840px) { .grid { grid-template-columns: 1fr; } }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
      margin-bottom: 16px;
    }
    .card-title { font-size: 1rem; font-weight: 700; margin-bottom: 10px; }
    .tag-bar { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0 4px; }
    .tag-btn {
      background: var(--surface);
      color: var(--text);
      border: 1px solid var(--border-soft);
      padding: 6px 13px;
      border-radius: 999px;
      cursor: pointer;
      font-size: 0.88rem;
    }
    .tag-btn.active {
      background: var(--accent);
      border-color: var(--accent);
      color: var(--btn-text);
      font-weight: 600;
    }
    .player-box {
      background: var(--surface);
      border: 1px solid var(--heading);
      border-radius: 10px;
      padding: 14px;
      margin-top: 14px;
    }
    .track-item {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 12px 14px;
      margin-bottom: 10px;
    }
    .track-item.playing { border-color: var(--heading); }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      background: var(--card);
      border: 1px solid var(--border-soft);
      border-radius: 999px;
      padding: 2px 9px;
      font-size: 0.78rem;
      margin: 6px 5px 0 0;
    }
    .pill button {
      background: none;
      border: none;
      color: var(--muted);
      cursor: pointer;
      padding: 0 2px;
      font-size: 0.8rem;
    }
    .pill button.up:hover { color: var(--heading); }
    .pill button.rm:hover { color: var(--danger); }
    input, select {
      padding: 8px 10px;
      border-radius: 8px;
      border: 1px solid var(--border-soft);
      background: var(--surface);
      color: var(--text);
      font-size: 0.88rem;
    }
    button.btn {
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--accent);
      background: var(--accent);
      color: var(--btn-text);
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
    }
    button.btn:hover { background: var(--accent-hover); }
    button.btn.ghost {
      background: var(--secondary);
      border-color: var(--border-soft);
      color: var(--text);
    }
    button.btn.ghost:hover { background: var(--secondary-hover); }
    button.btn.danger {
      background: transparent;
      border-color: var(--danger);
      color: var(--danger);
    }
    button.btn.danger:hover {
      background: var(--danger);
      color: var(--btn-text);
    }
    button.btn.sm { padding: 5px 10px; font-size: 0.8rem; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; }
    .small { font-size: 0.82rem; color: var(--muted); }
    .link-badge {
      display: inline-block;
      font-size: 0.75rem;
      color: var(--heading);
      margin-left: 6px;
    }
    .collected-box {
      margin-top: 10px;
      padding-top: 10px;
      border-top: 1px dashed var(--border-soft);
    }
    .collected-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      margin-top: 8px;
    }
    .yt-wrap {
      position: relative;
      width: 100%;
      padding-bottom: 56.25%;
      margin-top: 10px;
      border-radius: 8px;
      overflow: hidden;
      background: #000;
      display: none;
    }
    .yt-wrap iframe {
      position: absolute;
      inset: 0;
      width: 100%;
      height: 100%;
      border: 0;
    }
  </style>
</head>
<body>
  <div class="container">
    <div class="topbar">
      <div>
        <h1>個人歌單與標籤音樂平台</h1>
        <div class="subtitle">單一自訂歌單 · 依標籤挑選與續播 · 支援 YouTube / 音檔連結 / 本機檔</div>
      </div>
      <div class="row" style="margin-bottom:0;">
        <button id="themeToggleBtn" class="btn ghost sm" onclick="toggleTheme()">切換為白底</button>
      </div>
    </div>

    <div class="card">
      <div class="card-title">1. 標籤篩選與播放控制</div>
      <div id="tagBar" class="tag-bar"></div>

      <div class="player-box">
        <div class="small">目前播放</div>
        <div id="npTitle" style="font-size:1.1rem; font-weight:700; margin:4px 0;">歌單目前為空</div>
        <div id="npMeta" class="small">先在右側「新增曲目」加入歌曲，即可開始播放</div>
        <div class="row" style="margin-top:10px; margin-bottom:4px;">
          <button class="btn" onclick="startQueueFromTop()">播放此標籤</button>
          <button class="btn ghost" onclick="playShuffleQueue()">隨機播放</button>
          <button class="btn ghost" onclick="playNextInQueue()">下一首</button>
          <button class="btn ghost" onclick="sendFeedback('like')">按讚 +</button>
          <button class="btn ghost" onclick="sendFeedback('skip')">跳過 -</button>
        </div>
        <audio id="audioPlayer" controls style="width:100%; margin-top:8px; display:none;"></audio>
        <div id="ytWrap" class="yt-wrap">
          <iframe id="ytPlayer" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>
        </div>
      </div>
    </div>

    <div class="grid">
      <div>
        <div class="card">
          <div class="card-title">2. 歌單曲目與標籤調整</div>
          <div id="trackList"></div>
        </div>
      </div>

      <div>
        <div class="card">
          <div class="card-title">3. 新增曲目（YouTube / 音檔連結 / 本機檔）</div>
          <form id="uploadForm" onsubmit="handleUpload(event)">
            <div class="row">
              <input type="text" id="upTitle" placeholder="曲目名稱 *" required style="flex:1; min-width:160px;" />
              <input type="number" id="upBpm" value="90" min="40" max="200" style="width:82px;" title="BPM" />
            </div>
            <div class="row">
              <input type="url" id="upUrl" placeholder="YouTube 網址或音檔連結（https://...，選填）" style="width:100%;" />
            </div>
            <div class="row">
              <input type="text" id="upSource" placeholder="來源或創作者" value="使用者新增" style="flex:1; min-width:140px;" />
              <select id="upPreset" title="無連結或音檔時的示範音源">
                <option value="jazz_chill">示範音：放鬆爵士</option>
                <option value="forest">示範音：自然森林</option>
                <option value="energetic">示範音：熱血節奏</option>
              </select>
            </div>
            <div class="row">
              <input type="text" id="upTags" placeholder="標籤（逗號分隔，如：放鬆, 爵士樂）" value="放鬆" style="width:100%;" />
            </div>
            <div class="row">
              <input type="file" id="upFile" accept="audio/*" style="max-width:100%;" />
            </div>
            <button type="submit" class="btn">加入歌單</button>
          </form>
          <div id="statusMsg" class="small" style="color:var(--heading); margin-top:10px;"></div>
        </div>

        <div class="card">
          <div class="card-title">4. 一鍵收集（從已加入歌曲挑出指定標籤）</div>
          <div class="row" style="margin-bottom:6px;">
            <select id="collectTag" style="flex:1;"></select>
            <button class="btn" onclick="handleCollectByTag()">一鍵收集</button>
          </div>
          <div id="collectedResults" class="collected-box">
            <div class="small">選擇標籤並按「一鍵收集」，會從歌單中挑出符合的歌曲顯示在這裡。</div>
          </div>
        </div>
      </div>
    </div>
  </div>

  <script>
    const THEME_KEY = "music_proto_theme";
    const STORAGE_TRACKS_KEY = "music_proto_tracks_v1";
    const STORAGE_TAGS_KEY = "music_proto_tags_v1";

    let currentTag = "全部";
    let lastCollectedTag = "";
    let tracks = [];
    let allTracksCache = [];
    let queue = [];
    let currentIndex = -1;
    let synthTimer = null;
    let audioCtx = null;

    function applyTheme(theme) {
      const target = theme === "light" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", target);
      localStorage.setItem(THEME_KEY, target);
      const btn = document.getElementById("themeToggleBtn");
      if (btn) {
        btn.textContent = target === "dark" ? "切換為白底" : "切換為黑底";
      }
    }

    function toggleTheme() {
      const now = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(now === "dark" ? "light" : "dark");
    }

    function readLocalTracks() {
      try {
        const raw = localStorage.getItem(STORAGE_TRACKS_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
      } catch {
        return [];
      }
    }

    function readLocalTags() {
      try {
        const raw = localStorage.getItem(STORAGE_TAGS_KEY);
        const parsed = raw ? JSON.parse(raw) : null;
        return Array.isArray(parsed) ? parsed : null;
      } catch {
        return null;
      }
    }

    function saveLocalState(allTracksList, tagsList) {
      try {
        if (Array.isArray(allTracksList)) {
          localStorage.setItem(STORAGE_TRACKS_KEY, JSON.stringify(allTracksList));
        }
        if (Array.isArray(tagsList)) {
          localStorage.setItem(STORAGE_TAGS_KEY, JSON.stringify(tagsList));
        }
      } catch {
        // 忽略 localStorage 容量或權限例外
      }
    }

    function filterTracksByTagLocally(sourceTracks, tagName) {
      if (!tagName || tagName === "全部") {
        return [...sourceTracks];
      }
      return sourceTracks.filter(tr =>
        Array.isArray(tr.tags) && tr.tags.some(tg => tg.name === tagName && Number(tg.weight) > 0.1)
      );
    }

    function escapeHtml(str) {
      return String(str ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
    }

    function stopAllPlayers() {
      if (synthTimer) {
        clearInterval(synthTimer);
        synthTimer = null;
      }
      const audioEl = document.getElementById("audioPlayer");
      audioEl.pause();
      audioEl.removeAttribute("src");
      audioEl.style.display = "none";

      const ytWrap = document.getElementById("ytWrap");
      const ytFrame = document.getElementById("ytPlayer");
      ytFrame.src = "";
      ytWrap.style.display = "none";
    }

    async function loadData(tag = currentTag) {
      currentTag = tag;
      const localAll = readLocalTracks();
      const localTags = readLocalTags();

      try {
        const [res, allRes] = await Promise.all([
          fetch(`/api/tracks?tag=${encodeURIComponent(tag)}`),
          fetch("/api/tracks?tag=%E5%85%A8%E9%83%A8")
        ]);
        const data = await res.json();
        const allData = await allRes.json();

        let resolvedAll = allData.tracks || [];
        let resolvedFiltered = data.tracks || [];
        let resolvedTags = data.tags || [];

        if (!resolvedAll.length && localAll.length) {
          resolvedAll = localAll;
          resolvedFiltered = filterTracksByTagLocally(localAll, tag);
        }
        if (!resolvedTags.length && localTags) {
          resolvedTags = localTags;
        }

        allTracksCache = resolvedAll;
        tracks = resolvedFiltered;
        saveLocalState(resolvedAll, resolvedTags);

        queue = tracks.map(t => t.id);
        if (currentIndex >= queue.length) {
          currentIndex = queue.length ? 0 : -1;
        }

        renderTags(resolvedTags);
        renderCollectSelect(resolvedTags);
        renderTracks();
        if (lastCollectedTag) {
          await runCollectByTag(lastCollectedTag, false);
        }
      } catch {
        const fallbackTags = localTags || [];
        allTracksCache = localAll;
        tracks = filterTracksByTagLocally(localAll, tag);
        queue = tracks.map(t => t.id);
        if (currentIndex >= queue.length) {
          currentIndex = queue.length ? 0 : -1;
        }
        renderTags(fallbackTags);
        renderCollectSelect(fallbackTags);
        renderTracks();
      }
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

    function renderCollectSelect(tags) {
      const sel = document.getElementById("collectTag");
      const prev = sel.value;
      const names = tags.map(t => t.name);
      sel.innerHTML = names.map(n => `<option value="${escapeHtml(n)}">${escapeHtml(n)}</option>`).join("");
      if (prev && names.includes(prev)) {
        sel.value = prev;
      }
    }

    function renderTracks() {
      const list = document.getElementById("trackList");
      if (!tracks.length) {
        list.innerHTML = `<div class="small">目前沒有符合此條件的曲目，可在右側「新增曲目」加入歌曲。</div>`;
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
              <button class="up" title="加權" onclick='feedbackTag(${tr.id}, ${jsTag}, "upvote_tag")'>▲</button>
              <button class="rm" title="降權/移除" onclick='feedbackTag(${tr.id}, ${jsTag}, "remove_tag")'>×</button>
            </span>
          `;
        }).join("");

        let typeLabel = "";
        if (tr.source_type === "youtube") typeLabel = `<span class="link-badge">· YouTube</span>`;
        else if (tr.source_type === "external_link") typeLabel = `<span class="link-badge">· 外部連結</span>`;
        else if (tr.source_type === "uploaded") typeLabel = `<span class="link-badge">· 本機音檔</span>`;

        const jsTitle = JSON.stringify(tr.title);

        return `
          <div class="track-item ${tr.id === activeId ? "playing" : ""}">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
              <div>
                <strong>${escapeHtml(tr.title)}</strong>${typeLabel}
                <div class="small">${escapeHtml(tr.bpm)} BPM · ${escapeHtml(tr.artist_or_source)}</div>
              </div>
              <div class="row" style="margin-bottom:0; gap:6px;">
                <button class="btn sm" onclick="playTrackById(${tr.id})">播放</button>
                <button class="btn danger sm" onclick='deleteTrack(${tr.id}, ${jsTitle})'>刪除</button>
              </div>
            </div>
            <div>${pills}</div>
            <div class="row" style="margin-top:8px; margin-bottom:0;">
              <input type="text" id="addTagInput_${tr.id}" placeholder="新增標籤" style="width:130px; padding:5px 8px; font-size:0.8rem;" />
              <button class="btn ghost sm" onclick="addNewTag(${tr.id})">+ 標籤</button>
            </div>
          </div>
        `;
      }).join("");
    }

    async function deleteTrack(trackId, title) {
      if (!window.confirm("確定刪除?")) {
        return;
      }

      const activeId = queue[currentIndex];
      const res = await fetch(`/api/tracks/${trackId}`, { method: "DELETE" });
      if (res.ok) {
        const updatedLocal = readLocalTracks().filter(t => t.id !== trackId);
        saveLocalState(updatedLocal, readLocalTags());

        if (activeId === trackId) {
          stopAllPlayers();
          currentIndex = -1;
          document.getElementById("npTitle").textContent = "已刪除該曲目";
          document.getElementById("npMeta").textContent = "請選擇其他歌曲播放或重新加入曲目";
        }
        document.getElementById("statusMsg").textContent = `已刪除「${title}」`;
        await loadData(currentTag);
      } else {
        const err = await res.json().catch(() => ({}));
        document.getElementById("statusMsg").textContent = err.error || "刪除失敗";
      }
    }

    async function runCollectByTag(focusTag, syncFilter = true) {
      lastCollectedTag = focusTag;
      const res = await fetch("/api/tracks/collect-by-tag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ focus_tag: focusTag })
      });
      const data = await res.json();
      const box = document.getElementById("collectedResults");
      const matched = data.tracks || [];

      if (!matched.length) {
        box.innerHTML = `<div class="small">已加入的歌曲中，目前沒有「${escapeHtml(focusTag)}」標籤的曲目。</div>`;
      } else {
        box.innerHTML =
          `<div class="small">已挑出 ${matched.length} 首「${escapeHtml(focusTag)}」歌曲：</div>` +
          matched.map(tr => `
            <div class="collected-item">
              <div>
                <strong>${escapeHtml(tr.title)}</strong>
                <div class="small">${escapeHtml(tr.bpm)} BPM · 權重 ${escapeHtml(tr.tag_weight)}</div>
              </div>
              <button class="btn sm" onclick="playTrackById(${tr.id})">播放</button>
            </div>
          `).join("");
      }

      if (syncFilter) {
        await loadData(focusTag);
      }
    }

    async function handleCollectByTag() {
      const focusTag = document.getElementById("collectTag").value;
      if (!focusTag) return;
      await runCollectByTag(focusTag, true);
    }

    function playSynthPreset(preset, bpm) {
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
      let tr = tracks.find(t => t.id === id) || allTracksCache.find(t => t.id === id);
      if (!tr) return;

      if (!queue.includes(id)) {
        queue = [id, ...queue];
      }
      currentIndex = queue.indexOf(id);

      document.getElementById("npTitle").textContent = tr.title;
      document.getElementById("npMeta").textContent =
        `標籤：${tr.tags.map(t => t.name).join("、") || "無"} | ${tr.bpm} BPM | 情境：${tr.context_hint}`;

      await fetch("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ track_id: tr.id, action: "played", active_tag: currentTag })
      });

      stopAllPlayers();

      if (tr.source_type === "youtube" && tr.file_url) {
        const ytWrap = document.getElementById("ytWrap");
        const ytFrame = document.getElementById("ytPlayer");
        ytWrap.style.display = "block";
        ytFrame.src = tr.file_url;
      } else if (tr.file_url) {
        const audioEl = document.getElementById("audioPlayer");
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

    function playShuffleQueue() {
      const pool = tracks.length ? tracks.map(t => t.id) : allTracksCache.map(t => t.id);
      if (!pool.length) return;
      const shuffled = [...pool];
      for (let i = shuffled.length - 1; i > 0; i--) {
        const j = Math.floor(Math.random() * (i + 1));
        [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
      }
      queue = shuffled;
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
      fd.append("external_url", document.getElementById("upUrl").value);
      fd.append("artist_or_source", document.getElementById("upSource").value);
      fd.append("synth_preset", document.getElementById("upPreset").value);
      fd.append("tags", document.getElementById("upTags").value);
      const fileInput = document.getElementById("upFile");
      if (fileInput.files[0]) fd.append("audio_file", fileInput.files[0]);

      const res = await fetch("/api/tracks/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (res.ok) {
        document.getElementById("upTitle").value = "";
        document.getElementById("upUrl").value = "";
        fileInput.value = "";
        document.getElementById("statusMsg").textContent = "已加入歌單！";
        await loadData(currentTag);
      } else {
        document.getElementById("statusMsg").textContent = data.error || "新增失敗";
      }
    }

    applyTheme(localStorage.getItem(THEME_KEY) || "dark");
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
