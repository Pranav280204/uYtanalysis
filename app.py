import os
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta

from flask import Flask, render_template, abort, send_file, flash, redirect, url_for
import psycopg2
from psycopg2 import pool
import pandas as pd

app = Flask(__name__)
app.secret_key = os.urandom(24)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

# --- DB URL: reads from env, falls back to your SAME URL (as requested) ---
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://ytanalysis_db_user:Uqy7UPp7lOfu1sEHvVOKlWwozrhpZzCk@dpg-d46am6q4d50c73cgrkv0-a.oregon-postgres.render.com/ytanalysis_db?sslmode=require"
)

pg_pool: pool.SimpleConnectionPool | None = None

def init_pool():
    global pg_pool
    if pg_pool is None:
        pg_pool = psycopg2.pool.SimpleConnectionPool(minconn=1, maxconn=10, dsn=DATABASE_URL)
        logger.info("PostgreSQL pool initialized (viewer)")

@contextmanager
def get_conn():
    conn = None
    try:
        conn = pg_pool.getconn()
        yield conn
    finally:
        if conn:
            pg_pool.putconn(conn)

def run_query(sql, params=None, fetchone=False, fetchall=False):
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params or [])
            if fetchone:
                return cur.fetchone()
            if fetchall:
                return cur.fetchall()

def process_view_gains(video_id, rows, comparison_video_id=None):
    """
    rows: (date, timestamp, views, likes) ordered ASC by timestamp
    returns: (timestamp, views, likes, view_gain, like_gain, view_hourly_gain, view_like_ratio, like_hourly_gain, comp_view_ratio)
    """
    data = []
    for i, (date, ts, views, likes) in enumerate(rows):
        prev = rows[i-1] if i > 0 and rows[i-1][0] == date else None
        view_gain = (views - prev[2]) if prev else 0
        like_gain = (likes - prev[3]) if prev else 0
        view_like_ratio = round(views / likes, 2) if likes else 0

        # hourly gains
        ts_dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        one_hour_ago = (ts_dt - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

        prev_v = run_query("""
            SELECT views FROM views
            WHERE video_id = %s AND date = %s AND timestamp <= %s
            ORDER BY timestamp DESC LIMIT 1
        """, (video_id, date, one_hour_ago), fetchone=True)
        view_hourly_gain = views - prev_v[0] if prev_v else 0

        prev_l = run_query("""
            SELECT likes FROM views
            WHERE video_id = %s AND date = %s AND timestamp <= %s
            ORDER BY timestamp DESC LIMIT 1
        """, (video_id, date, one_hour_ago), fetchone=True)
        like_hourly_gain = likes - prev_l[0] if prev_l else 0

        comp_view_ratio = None  # keep simple/fast

        data.append((ts, views, likes, view_gain, like_gain, view_hourly_gain, view_like_ratio, like_hourly_gain, comp_view_ratio))
    return data

# -------------------- Routes (read-only) --------------------
@app.route("/")
def index():
    try:
        videos = []
        video_list = run_query("""
            SELECT video_id, name, is_tracking, comparison_video_id
            FROM video_list
            ORDER BY name
        """, fetchall=True) or []

        for video_id, name, is_tracking, comparison_video_id in video_list:
            dates_rows = run_query("""
                SELECT DISTINCT date
                FROM views
                WHERE video_id = %s
                ORDER BY date DESC
            """, (video_id,), fetchall=True) or []
            dates = [r[0] for r in dates_rows]

            daily_data = {}
            for d in dates:
                rows = run_query("""
                    SELECT date, timestamp, views, likes
                    FROM views
                    WHERE video_id = %s AND date = %s
                    ORDER BY timestamp ASC
                """, (video_id, d), fetchall=True) or []
                daily_data[d] = process_view_gains(video_id, rows, comparison_video_id)

            videos.append({
                "video_id": video_id,
                "name": name,
                "daily_data": daily_data,
                "is_tracking": bool(is_tracking),
                "comparison_video_id": comparison_video_id
            })

        # Tell Jinja this is view-only so buttons/forms can be hidden
        app.jinja_env.globals["READ_ONLY"] = True
        return render_template("index.html", videos=videos, error_message=None)
    except Exception as e:
        logger.error(f"Index error: {e}", exc_info=True)
        return render_template("index.html", videos=[], error_message="Failed to load data.")

@app.route("/export/<video_id>")
def export(video_id):
    """Optional: keep export (still read-only). Remove if you don't want it."""
    try:
        res = run_query("SELECT name FROM video_list WHERE video_id = %s", (video_id,), fetchone=True)
        if not res:
            flash("Video not found.", "error")
            return redirect(url_for("index"))
        name = res[0]

        rows = run_query("""
            SELECT date, timestamp, views, likes
            FROM views
            WHERE video_id = %s
            ORDER BY date, timestamp
        """, (video_id,), fetchall=True) or []

        data = []
        for i, row in enumerate(rows):
            date, ts, views, likes = row
            prev_row = rows[i-1] if i > 0 and rows[i-1][0] == date else None
            view_gain = (views - prev_row[2]) if prev_row else 0
            like_gain = (likes - prev_row[3]) if prev_row else 0
            view_like_ratio = round(views / likes, 2) if likes else 0

            ts_dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            one_hour_ago = (ts_dt - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

            prev_v = run_query("""
                SELECT views FROM views
                WHERE video_id = %s AND date = %s AND timestamp <= %s
                ORDER BY timestamp DESC LIMIT 1
            """, (video_id, date, one_hour_ago), fetchone=True)
            view_hourly_gain = views - prev_v[0] if prev_v else 0

            prev_l = run_query("""
                SELECT likes FROM views
                WHERE video_id = %s AND date = %s AND timestamp <= %s
                ORDER BY timestamp DESC LIMIT 1
            """, (video_id, date, one_hour_ago), fetchone=True)
            like_hourly_gain = likes - prev_l[0] if prev_l else 0

            data.append({
                "Date": date,
                "Timestamp": ts,
                "Views": views,
                "Likes": likes,
                "View Gain": view_gain,
                "Like Gain": like_gain,
                "View Hourly Gain": view_hourly_gain,
                "Like Hourly Gain": like_hourly_gain,
                "Views/Likes Ratio": view_like_ratio,
                "Comparison View Ratio": None
            })

        df = pd.DataFrame(data)
        file_path = f"youtube_stats_{video_id}.xlsx"
        df.to_excel(file_path, sheet_name=name[:31], index=False, engine="openpyxl")
        return send_file(file_path, as_attachment=True, download_name=f"{name}_stats.xlsx")
    except Exception as e:
        logger.error(f"Export error: {e}", exc_info=True)
        flash("Error exporting data.", "error")
        return redirect(url_for("index"))

@app.route("/healthz")
def healthz():
    try:
        run_query("SELECT 1", fetchone=True)
        return "ok", 200
    except Exception:
        return "db error", 500

# --- Bootstrap ---
def init_app():
    init_pool()
    logger.info("Viewer app ready (same DB URL).")

init_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10000)))
