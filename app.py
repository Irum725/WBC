# -*- coding: utf-8 -*-
"""
WBC 스크린야구 기록 관리 시스템 - Flask 메인 애플리케이션
세계로교회 World Believers Club
"""
from flask import (Flask, render_template, request, jsonify,
                   redirect, url_for, send_file, flash, session)
import sys, os, io, sqlite3, json
from datetime import date, datetime
from functools import wraps
try:
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
except Exception:
    pass

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'wbc-screen-baseball-secret-2026')
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'wbc_data.db')

# 운영진 마스터 비밀번호 (교회 전화번호 뒷자리 7500, 환경변수 ADMIN_PASSWORD로 변경 가능)
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD', '7500')

# ─────────────────────────────────────────────
# 운영진 인증 헬퍼 및 컨텍스트
# ─────────────────────────────────────────────
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('is_admin'):
            if request.is_json or request.path.startswith('/api/'):
                return jsonify({'ok': False, 'err': '운영진 권한이 필요합니다. 먼저 로그인해주세요.'}), 401
            flash('🔒 운영진 권한이 필요한 기능입니다. 비밀번호를 입력해주세요.', 'warning')
            return redirect(url_for('login_page', next=request.url))
        return f(*args, **kwargs)
    return decorated_function

# 야구 표준 타율/장타율/출루율 포맷팅 (1.000 이상은 1.000 / 1.500 / 2.000 등 정수부 보존, 1미만은 .333 표기)
def fmt_rate(val):
    if val is None:
        return ".000"
    try:
        v = float(val)
    except (ValueError, TypeError):
        return ".000"
    if v >= 1.0:
        return f"{v:.3f}"
    s = f"{v:.3f}"
    if s.startswith('0.'):
        return s[1:]
    return s

# ─────────────────────────────────────────────
# 교회 직분 / 직책 명칭 포맷팅 헬퍼 (담임목사, 목사, 장로, 집사 등)
# ─────────────────────────────────────────────
def format_player_display(name, title=''):
    """기본 표기: '김형찬 담임목사', '김진혁 집사' (직책 없으면 '김진혁')"""
    t = (title or '').strip()
    return f"{name} {t}".strip() if t else name

def format_player_honorific(name, title=''):
    """예우 존칭 표기: '김형찬 담임목사님', '김응관 목사님', '정재홍 장로님', '김진혁 집사님'"""
    t = (title or '').strip()
    if not t or t == '성도':
        return f"{name} 성도님"
    if t == '담임목사':
        return f"{name} 담임목사님"
    if t in ('목사', '장로', '권사', '집사', '안수집사'):
        return f"{name} {t}님"
    if t.endswith('님'):
        return f"{name} {t}"
    return f"{name} {t}님"

@app.template_filter('rate')
def rate_filter(val):
    return fmt_rate(val)

@app.template_filter('pname')
def pname_filter(p_or_name, title=''):
    if isinstance(p_or_name, dict):
        return format_player_display(p_or_name.get('name', ''), p_or_name.get('title', ''))
    if hasattr(p_or_name, '__getitem__') and not isinstance(p_or_name, str):
        try:
            return format_player_display(p_or_name['name'], p_or_name['title'] if 'title' in p_or_name.keys() else '')
        except:
            pass
    return format_player_display(str(p_or_name), title)

@app.template_filter('phonor')
def phonor_filter(p_or_name, title=''):
    if isinstance(p_or_name, dict):
        return format_player_honorific(p_or_name.get('name', ''), p_or_name.get('title', ''))
    if hasattr(p_or_name, '__getitem__') and not isinstance(p_or_name, str):
        try:
            return format_player_honorific(p_or_name['name'], p_or_name['title'] if 'title' in p_or_name.keys() else '')
        except:
            pass
    return format_player_honorific(str(p_or_name), title)

def get_available_years(conn=None):
    close_conn = False
    if conn is None:
        conn = get_db()
        close_conn = True
    try:
        rows = conn.execute('''
            SELECT DISTINCT substr(game_date, 1, 4) AS y
            FROM games
            WHERE game_date IS NOT NULL AND length(game_date) >= 4
            ORDER BY y DESC
        ''').fetchall()
        years = {r['y'] for r in rows if r['y'] and r['y'].isdigit()}
    finally:
        if close_conn:
            conn.close()
    # 현재 연도 및 기본 시즌(2026, 2027) 보장
    cur_year = str(datetime.now().year)
    years.add(cur_year)
    years.add('2026')
    years.add('2027')
    return sorted(years, reverse=True)


def get_selected_year(conn=None):
    req_year = request.args.get('year')
    if req_year in ('all',) or (req_year and req_year.isdigit() and len(req_year) == 4):
        session['selected_year'] = req_year
        return req_year

    sess_year = session.get('selected_year')
    if sess_year in ('all',) or (sess_year and str(sess_year).isdigit() and len(str(sess_year)) == 4):
        return str(sess_year)

    close_conn = False
    if conn is None:
        conn = get_db()
        close_conn = True
    try:
        row = conn.execute(
            'SELECT substr(game_date, 1, 4) AS y FROM games WHERE game_date IS NOT NULL ORDER BY game_date DESC, id DESC LIMIT 1'
        ).fetchone()
        default_year = row['y'] if (row and row['y']) else str(datetime.now().year)
    finally:
        if close_conn:
            conn.close()
    session['selected_year'] = default_year
    return default_year


@app.route('/set-season/<year>')
def set_season(year):
    if year == 'all' or (year.isdigit() and len(year) == 4):
        session['selected_year'] = year
    next_url = request.args.get('next') or request.referrer or url_for('index')
    return redirect(next_url)


@app.context_processor
def inject_auth():
    conn = get_db()
    try:
        avail_years = get_available_years(conn)
        sel_year = get_selected_year(conn)
    finally:
        conn.close()
    return {
        'is_admin': session.get('is_admin', False),
        'fmt_rate': fmt_rate,
        'fmt_title': format_player_display,
        'fmt_honor': format_player_honorific,
        'selected_year': sel_year,
        'available_years': avail_years,
    }

# ─────────────────────────────────────────────
# DB 헬퍼 (WAL 모드 & Busy Timeout 동시성 강화)
# ─────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    conn.execute('PRAGMA journal_mode = WAL')
    conn.execute('PRAGMA busy_timeout = 5000')
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    c.executescript('''
        CREATE TABLE IF NOT EXISTS players (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            name      TEXT NOT NULL,
            team      TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS games (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            game_date        TEXT NOT NULL,
            game_number      INTEGER,
            location         TEXT DEFAULT '스크린야구장',
            world_score      INTEGER,
            believers_score  INTEGER,
            notes            TEXT,
            created_at       TEXT DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS batting_records (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            game_id     INTEGER NOT NULL,
            player_id   INTEGER NOT NULL,
            team        TEXT NOT NULL,
            batting_order INTEGER DEFAULT 0,
            inn1  TEXT, inn2  TEXT, inn3  TEXT, inn4  TEXT, inn5  TEXT,
            inn6  TEXT, inn7  TEXT, inn8  TEXT, inn9  TEXT,
            inn10 TEXT, inn11 TEXT, inn12 TEXT, inn13 TEXT,
            ab        INTEGER DEFAULT 0,
            hits      INTEGER DEFAULT 0,
            singles   INTEGER DEFAULT 0,
            doubles   INTEGER DEFAULT 0,
            triples   INTEGER DEFAULT 0,
            hr        INTEGER DEFAULT 0,
            rbi       INTEGER DEFAULT 0,
            bb        INTEGER DEFAULT 0,
            k         INTEGER DEFAULT 0,
            out_count INTEGER DEFAULT 0,
            dp        INTEGER DEFAULT 0,
            avg REAL DEFAULT 0.0,
            slg REAL DEFAULT 0.0,
            obp REAL DEFAULT 0.0,
            FOREIGN KEY (game_id)   REFERENCES games(id)   ON DELETE CASCADE,
            FOREIGN KEY (player_id) REFERENCES players(id)
        );
        CREATE TABLE IF NOT EXISTS active_match_draft (
            id              INTEGER PRIMARY KEY CHECK (id = 1),
            is_locked       INTEGER DEFAULT 0,
            match_type      TEXT DEFAULT '2teams',
            game_date       TEXT,
            game_number     INTEGER,
            location        TEXT,
            notes           TEXT,
            setup_data      TEXT,
            attendees_data  TEXT,
            split_result    TEXT,
            locked_at       TEXT,
            updated_at      TEXT DEFAULT (datetime('now','localtime'))
        );
    ''')
    cnt = c.execute('SELECT COUNT(*) FROM players').fetchone()[0]
    if cnt == 0:
        seed = [
            ('김진혁','World'),('김응관','World'),('이주호','World'),
            ('배석원','World'),('황주현','World'),('이성수','World'),
            ('김신광','Believers'),('김석희','Believers'),('박동진','Believers'),
            ('임명길','Believers'),('정재홍','Believers'),('이승원','Believers'),
            ('서관승','Believers'),('이종욱','Believers'),
        ]
        c.executemany('INSERT INTO players(name,team) VALUES(?,?)', seed)
    
    # Check if match_type and score_details columns exist in games
    cols = [col[1] for col in c.execute("PRAGMA table_info(games)").fetchall()]
    if 'match_type' not in cols:
        c.execute("ALTER TABLE games ADD COLUMN match_type TEXT DEFAULT '2teams'")
    if 'score_details' not in cols:
        c.execute("ALTER TABLE games ADD COLUMN score_details TEXT DEFAULT ''")

    # Check if title column exists in players
    p_cols = [col[1] for col in c.execute("PRAGMA table_info(players)").fetchall()]
    if 'title' not in p_cols:
        c.execute("ALTER TABLE players ADD COLUMN title TEXT DEFAULT ''")

    conn.commit()
    conn.close()

# ─────────────────────────────────────────────
# 기호 파싱 / 통계 계산
# ─────────────────────────────────────────────
def parse_sym(s):
    if s is None: s = ''
    s = str(s).strip()
    if s in ('','-'): return dict(ab=0,hits=0,singles=0,doubles=0,triples=0,hr=0,k=0,out=0,dp=0)
    if s == '1':  return dict(ab=1,hits=1,singles=1,doubles=0,triples=0,hr=0,k=0,out=0,dp=0)
    if s == '2':  return dict(ab=1,hits=1,singles=0,doubles=1,triples=0,hr=0,k=0,out=0,dp=0)
    if s == '3':  return dict(ab=1,hits=1,singles=0,doubles=0,triples=1,hr=0,k=0,out=0,dp=0)
    if s in ('★','HR','4'): return dict(ab=1,hits=1,singles=0,doubles=0,triples=0,hr=1,k=0,out=0,dp=0)
    if s == 'K':  return dict(ab=1,hits=0,singles=0,doubles=0,triples=0,hr=0,k=1,out=0,dp=0)
    if s == 'O':  return dict(ab=1,hits=0,singles=0,doubles=0,triples=0,hr=0,k=0,out=1,dp=0)
    if s == 'DP': return dict(ab=1,hits=0,singles=0,doubles=0,triples=0,hr=0,k=0,out=0,dp=1)
    return dict(ab=0,hits=0,singles=0,doubles=0,triples=0,hr=0,k=0,out=0,dp=0)

def calc_stats(innings):
    t = dict(ab=0,hits=0,singles=0,doubles=0,triples=0,hr=0,k=0,out=0,dp=0)
    for sym in innings:
        p = parse_sym(sym)
        for k in t: t[k] += p[k]
    ab = t['ab']
    t['avg'] = round(t['hits']/ab,3) if ab>0 else 0.0
    slg_tb  = t['singles']+t['doubles']*2+t['triples']*3+t['hr']*4
    t['slg'] = round(slg_tb/ab,3) if ab>0 else 0.0
    t['obp'] = t['avg']
    return t

def fmt_date(d):
    try:
        dt = datetime.strptime(str(d),'%Y-%m-%d')
        return f"{dt.year}년 {dt.month:02d}월 {dt.day:02d}일"
    except:
        return str(d)

def fmt_badge_date(d):
    try:
        import re
        m = re.search(r'(\d{4})[^\d]+(\d{1,2})[^\d]+(\d{1,2})', str(d))
        if m:
            return f"{m.group(1)}. {int(m.group(2))}. {int(m.group(3))}"
        dt = datetime.strptime(str(d),'%Y-%m-%d')
        return f"{dt.year}. {dt.month}. {dt.day}"
    except:
        return str(d)

# ─────────────────────────────────────────────
# 운영진 인증 라우트
# ─────────────────────────────────────────────
@app.route('/login', methods=['GET', 'POST'])
def login_page():
    next_url = request.args.get('next') or request.form.get('next') or url_for('index')
    if request.method == 'POST':
        pw = request.form.get('password', '').strip()
        if pw == ADMIN_PASSWORD:
            session['is_admin'] = True
            flash('🔓 운영진 모드로 로그인되었습니다.', 'success')
            return redirect(next_url)
        else:
            flash('❌ 비밀번호가 올바르지 않습니다. 다시 확인해주세요.', 'danger')
            return render_template('login.html', next=next_url)
    return render_template('login.html', next=next_url)

@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json() or {}
    pw = str(data.get('password', '')).strip()
    if pw == ADMIN_PASSWORD:
        session['is_admin'] = True
        return jsonify({'ok': True, 'msg': '로그인 성공'})
    return jsonify({'ok': False, 'err': '비밀번호가 올바르지 않습니다.'}), 401

@app.route('/logout', methods=['GET', 'POST'])
def logout():
    session.pop('is_admin', None)
    flash('🔒 로그아웃되었습니다. 일반 열람 모드로 전환됩니다.', 'info')
    return redirect(request.referrer or url_for('index'))

# ─────────────────────────────────────────────
# 전광판(Scoreboard) 데이터 파싱 헬퍼
# ─────────────────────────────────────────────
def get_scoreboard_data(game, conn=None):
    if not game:
        return None
    details = {}
    if game['score_details']:
        try:
            details = json.loads(game['score_details'])
        except Exception:
            details = {}
    
    gid = game['id']
    close_conn = False
    if conn is None:
        conn = get_db()
        close_conn = True
        
    t_stats = conn.execute('''
        SELECT team, SUM(ab) tab, SUM(hits) thits, SUM(hr) thr, SUM(rbi) trbi
        FROM batting_records WHERE game_id = ?
        GROUP BY team
    ''', (gid,)).fetchall()
    
    stat_map = {row['team']: dict(row) for row in t_stats}
    if close_conn:
        conn.close()

    # details 내부에 'scoreboard'가 있거나, details 자체가 'teams'를 가지고 있는 경우
    sb_obj = details.get('scoreboard') if isinstance(details.get('scoreboard'), dict) else details
    if sb_obj.get('teams') and isinstance(sb_obj['teams'], list):
        teams = []
        for t in sb_obj['teams']:
            t_copy = dict(t)
            t_name = t_copy.get('name', 'Team')
            # 안타 수 및 홈런 수는 타격 기록에서 최신 반영
            if t_name in stat_map:
                t_copy['h'] = stat_map[t_name].get('thits', t_copy.get('h', 0))
                t_copy['hr'] = stat_map[t_name].get('thr', t_copy.get('hr', 0))
            if not t_copy.get('badge_class'):
                t_copy['badge_class'] = f"badge-{t_name.lower()}"
            teams.append(t_copy)
        
        # 승패 여부 계산
        if len(teams) >= 2:
            r0 = int(teams[0].get('r', 0) or 0)
            r1 = int(teams[1].get('r', 0) or 0)
            teams[0]['is_winner'] = r0 > r1
            teams[1]['is_winner'] = r1 > r0

        return {
            'innings_count': sb_obj.get('innings_count', 9),
            'start_inning': sb_obj.get('start_inning', 4),
            'played_innings': sb_obj.get('played_innings', 6),
            'note': sb_obj.get('note', '정규 전광판 경기'),
            'teams': teams
        }
        
    w_score = game['world_score'] if game['world_score'] is not None else 0
    b_score = game['believers_score'] if game['believers_score'] is not None else 0
    
    # 경기 대진에 맞게 팀 추출 (details에 저장된 팀 매치업 우선)
    t1_name = 'Believers'
    t2_name = 'World'
    t1_score = b_score
    t2_score = w_score

    # score_details가 단순 매핑 {team1: s1, team2: s2}인 경우
    simple_keys = [k for k in details.keys() if k not in ('room1', 'room2', 'scoreboard', 'teams')]
    if len(simple_keys) >= 2:
        t1_name = simple_keys[0]
        t2_name = simple_keys[1]
        t1_score = details[t1_name]
        t2_score = details[t2_name]

    teams = [
        {
            'name': t1_name,
            'team_name': f"{t1_name} 🔥" if t1_name == 'Believers' else f"{t1_name} ⚡",
            'badge_class': f"badge-{t1_name.lower()}",
            'order': 'top',
            'order_label': '초 (선공)',
            'scores': ['-'] * 9,
            'r': t1_score,
            'h': stat_map.get(t1_name, {}).get('thits', 0),
            'e': 0,
            'hr': stat_map.get(t1_name, {}).get('thr', 0),
            'is_winner': t1_score > t2_score
        },
        {
            'name': t2_name,
            'team_name': f"{t2_name} ⚡" if t2_name == 'World' else f"{t2_name} 🔥",
            'badge_class': f"badge-{t2_name.lower()}",
            'order': 'bottom',
            'order_label': '말 (후공)',
            'scores': ['-'] * 9,
            'r': t2_score,
            'h': stat_map.get(t2_name, {}).get('thits', 0),
            'e': 0,
            'hr': stat_map.get(t2_name, {}).get('thr', 0),
            'is_winner': t2_score > t1_score
        }
    ]
    return {
        'innings_count': 9,
        'start_inning': 4,
        'played_innings': 6,
        'note': '스크린 6이닝 매치 (4회~9회 진행)',
        'teams': teams
    }

# ─────────────────────────────────────────────
# 라우트
# ─────────────────────────────────────────────
@app.route('/')
def index():
    conn = get_db()
    sel_year = get_selected_year(conn)
    is_all = (sel_year == 'all')
    g_where = '' if is_all else 'WHERE substr(game_date, 1, 4) = ?'
    g_params = () if is_all else (sel_year,)

    latest = conn.execute(
        f'SELECT * FROM games {g_where} ORDER BY game_date DESC, id DESC LIMIT 1',
        g_params
    ).fetchone()
    game_count = conn.execute(
        f'SELECT COUNT(*) FROM games {g_where}',
        g_params
    ).fetchone()[0]
    total_players = conn.execute('SELECT COUNT(*) FROM players WHERE is_active = 1').fetchone()[0]

    # 시즌 종합 통계
    br_join = '' if is_all else 'JOIN games g ON g.id = br.game_id WHERE substr(g.game_date, 1, 4) = ?'
    season_row = conn.execute(f'''
        SELECT COALESCE(SUM(br.ab), 0) tab,
               COALESCE(SUM(br.hits), 0) th,
               COALESCE(SUM(br.hr), 0) thr,
               COALESCE(SUM(br.rbi), 0) trbi
        FROM batting_records br
        {br_join}
    ''', g_params).fetchone()
    season_hits = season_row['th']
    season_hr = season_row['thr']
    season_rbi = season_row['trbi']
    season_avg = round(season_row['th'] / season_row['tab'], 3) if season_row['tab'] > 0 else 0.0

    # TOP 5 선수 (p.id 포함)
    top5_where = '' if is_all else 'WHERE substr(g.game_date, 1, 4) = ?'
    top5_rows = conn.execute(f'''
        SELECT p.id, p.name, p.team, p.title,
               COUNT(DISTINCT br.game_id) games,
               SUM(br.ab) tab, SUM(br.hits) th, SUM(br.hr) thr, SUM(br.rbi) trbi,
               CASE WHEN SUM(br.ab)>0
                    THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab),3)
                    ELSE 0 END savg,
               CASE WHEN SUM(br.ab)>0
                    THEN ROUND(CAST(SUM(br.singles)+SUM(br.doubles)*2+SUM(br.triples)*3+SUM(br.hr)*4 AS REAL)/SUM(br.ab),3)
                    ELSE 0 END sslg
        FROM batting_records br
        JOIN players p ON p.id=br.player_id
        JOIN games g ON g.id=br.game_id
        {top5_where}
        GROUP BY p.id HAVING SUM(br.ab)>=1
        ORDER BY savg DESC, sslg DESC, thr DESC, trbi DESC, tab DESC
        LIMIT 5
    ''', g_params).fetchall()
    badges_map = get_all_player_badges(conn)
    top5 = []
    for r in top5_rows:
        d = dict(r)
        badges = badges_map.get(d['id'], {})
        d['condition_badge'] = badges.get('condition')
        d['growth_badge'] = badges.get('growth')
        top5.append(d)

    latest_recs = []
    latest_team_stats = {}
    latest_awards = {}
    scoreboard = None
    if latest:
        gid = latest['id']
        scoreboard = get_scoreboard_data(latest, conn)
        latest_recs = conn.execute('''
            SELECT p.name,p.title,br.team,br.ab,br.hits,br.hr,br.avg,br.slg,br.batting_order
            FROM batting_records br JOIN players p ON p.id=br.player_id
            WHERE br.game_id=? ORDER BY br.team, br.batting_order
        ''', (gid,)).fetchall()

        t_stats = conn.execute('''
            SELECT team, SUM(ab) tab, SUM(hits) thits, SUM(hr) thr, SUM(rbi) trbi
            FROM batting_records WHERE game_id = ?
            GROUP BY team
        ''', (gid,)).fetchall()
        for row in t_stats:
            latest_team_stats[row['team']] = dict(row)

        latest_awards = calc_game_awards(gid)

    conn.close()
    return render_template('index.html',
        latest=latest, game_count=game_count, total_players=total_players,
        season_hits=season_hits, season_hr=season_hr, season_rbi=season_rbi, season_avg=season_avg,
        top5=top5, latest_recs=latest_recs, latest_team_stats=latest_team_stats,
        latest_awards=latest_awards, scoreboard=scoreboard, fmt_date=fmt_date)

# ─────────────────────────────────────────────
# 선수 컨디션(최근 경기력) & 성장(라이징 스타) 분석 엔진
# ─────────────────────────────────────────────
def get_all_player_badges(conn):
    """
    모든 선수의 출전 경기 기록을 바탕으로:
    1) 최근 경기력/컨디션 뱃지 (Condition Badge: 불방망이, 상승세, 안타 행진, 안타 조준 등)
    2) 성장 및 눈여겨볼 기대주 뱃지 (Growth Badge: 주목할 라이징 스타, 폭풍 성장주, 급상승 다크호스, 특급 해결사, 잠재력 폭발 등)
    를 계산하여 {player_id: {'condition': {...}, 'growth': {...}}} 형태로 반환
    """
    history_rows = conn.execute('''
        SELECT br.player_id, br.game_id, g.game_date, g.game_number,
               br.ab, br.hits, br.singles, br.doubles, br.triples, br.hr, br.rbi, br.avg, br.slg
        FROM batting_records br
        JOIN games g ON g.id = br.game_id
        ORDER BY br.player_id ASC, g.game_date ASC, g.id ASC
    ''').fetchall()

    player_games = {}
    for r in history_rows:
        pid = r['player_id']
        if pid not in player_games:
            player_games[pid] = []
        player_games[pid].append(dict(r))

    all_players = conn.execute('SELECT id, name FROM players').fetchall()
    result = {}

    for p in all_players:
        pid = p['id']
        games = player_games.get(pid, [])
        m = len(games)

        if not games:
            c_badge = {
                'text': '출전 대기',
                'icon': 'fa-solid fa-hourglass-start',
                'emoji': '⏳',
                'class': 'bg-light text-secondary border',
                'desc': '첫 경기 데뷔를 기다리는 기대주'
            }
            g_badge = {
                'text': '새로운 기대주',
                'icon': 'fa-solid fa-seedling',
                'emoji': '🌱',
                'class': 'bg-light text-success border',
                'desc': '그라운드를 빛낼 새로운 기대주!'
            }
        else:
            last = games[-1]
            last_h = last.get('hits', 0)
            last_hr = last.get('hr', 0)
            last_rbi = last.get('rbi', 0)
            last_avg = last.get('avg', 0.0)

            # 1. Condition Badge (최근 경기력/타격감)
            if last_h >= 3 or last_hr >= 1 or (last_h >= 2 and last_rbi >= 2) or last_avg >= 0.700:
                c_badge = {
                    'text': '불방망이',
                    'icon': 'fa-solid fa-fire',
                    'emoji': '🔥',
                    'class': 'bg-danger text-white',
                    'desc': f'최근 경기 맹타 폭발! ({last_h}안타{f" {last_hr}홈런" if last_hr > 0 else ""} {last_rbi}타점)'
                }
            elif last_h >= 2 or last_avg >= 0.500:
                c_badge = {
                    'text': '상승세',
                    'icon': 'fa-solid fa-bolt',
                    'emoji': '⚡',
                    'class': 'bg-warning text-dark',
                    'desc': f'최근 경기 멀티히트! ({last_h}안타, 컨디션 쾌조)'
                }
            elif last_h >= 1:
                c_badge = {
                    'text': '안타 행진',
                    'icon': 'fa-solid fa-arrow-trend-up',
                    'emoji': '🟢',
                    'class': 'bg-success text-white',
                    'desc': f'최근 경기 안타 기록! ({last_h}안타)'
                }
            else:
                c_badge = {
                    'text': '안타 조준',
                    'icon': 'fa-solid fa-crosshairs',
                    'emoji': '🎯',
                    'class': 'bg-light text-secondary border',
                    'desc': '영점 조절 완료! 안타 조준 중'
                }

            # 2. Growth Badge (성장 추세 및 눈여겨볼 기대주)
            if m >= 2:
                mid = m // 2
                early = games[:mid]
                recent = games[mid:]
                early_ab = sum(g.get('ab', 0) for g in early)
                early_h = sum(g.get('hits', 0) for g in early)
                early_avg = (early_h / early_ab) if early_ab > 0 else 0.0
                rec_ab = sum(g.get('ab', 0) for g in recent)
                rec_h = sum(g.get('hits', 0) for g in recent)
                rec_avg = (rec_h / rec_ab) if rec_ab > 0 else 0.0
                diff = rec_avg - early_avg

                if early_avg <= 0.250 and (rec_avg >= 0.333 or rec_h >= 2):
                    g_badge = {
                        'text': '주목할 라이징 스타',
                        'icon': 'fa-solid fa-star',
                        'emoji': '🌟',
                        'class': 'bg-warning-subtle text-dark border border-warning',
                        'desc': '초기 부진을 딛고 기량이 일취월장하는 특급 라이징 스타!'
                    }
                elif diff >= 0.150:
                    g_badge = {
                        'text': '폭풍 성장주',
                        'icon': 'fa-solid fa-rocket',
                        'emoji': '🚀',
                        'class': 'bg-danger-subtle text-danger border border-danger',
                        'desc': '타격 감각이 급성장하며 가파른 상승 곡선을 그리는 기대주!'
                    }
                elif rec_avg >= early_avg:
                    g_badge = {
                        'text': '급상승 다크호스',
                        'icon': 'fa-solid fa-chart-line',
                        'emoji': '📈',
                        'class': 'bg-success-subtle text-success border border-success',
                        'desc': '경기를 치를수록 위협적으로 진화하는 다크호스!'
                    }
                else:
                    g_badge = {
                        'text': '잠재력 충전',
                        'icon': 'fa-solid fa-gem',
                        'emoji': '💎',
                        'class': 'bg-info-subtle text-info-emphasis border border-info',
                        'desc': '타석 경험을 바탕으로 언제든 폭발할 수 있는 특급 원석!'
                    }
            else:
                # 1경기 출전 데이터 기반
                h = last.get('hits', 0)
                ab = last.get('ab', 0)
                hr = last.get('hr', 0)
                if hr >= 1 or h >= 3:
                    g_badge = {
                        'text': '특급 해결사',
                        'icon': 'fa-solid fa-crown',
                        'emoji': '👑',
                        'class': 'bg-primary-subtle text-primary border border-primary',
                        'desc': '팀의 득점을 책임지는 핵심 슬러거'
                    }
                elif h >= 2:
                    g_badge = {
                        'text': '잠재력 폭발',
                        'icon': 'fa-solid fa-gem',
                        'emoji': '💎',
                        'class': 'bg-info-subtle text-info-emphasis border border-info',
                        'desc': '날카로운 타격 감각을 뽐내는 핵심 전력'
                    }
                elif ab == 1 and h == 1:
                    g_badge = {
                        'text': '주목할 라이징 스타',
                        'icon': 'fa-solid fa-star',
                        'emoji': '🌟',
                        'class': 'bg-warning-subtle text-dark border border-warning',
                        'desc': '100% 출루 감각의 빛나는 타격 센스!'
                    }
                elif h >= 1:
                    g_badge = {
                        'text': '급상승 다크호스',
                        'icon': 'fa-solid fa-chart-line',
                        'emoji': '📈',
                        'class': 'bg-success-subtle text-success border border-success',
                        'desc': '안타 생산력을 갖춘 상대가 경계할 다크호스!'
                    }
                else:
                    g_badge = {
                        'text': '도약 대기 기대주',
                        'icon': 'fa-solid fa-rocket',
                        'emoji': '🚀',
                        'class': 'bg-secondary-subtle text-secondary border',
                        'desc': '차곡차곡 쌓인 타석 경험, 다음 경기 반등 예약!'
                    }

        result[pid] = {
            'condition': c_badge,
            'growth': g_badge
        }

    return result

# ─────────────────────────────────────────────
# 스마트 참석자 팀 자동 분배 & 타순 추천 로직
# ─────────────────────────────────────────────
def get_players_with_season_stats(conn):
    rows = conn.execute('''
        SELECT p.id, p.name, p.team, p.title, p.is_active,
               COUNT(DISTINCT br.game_id) AS games_count,
               COALESCE(SUM(br.ab), 0) AS season_ab,
               COALESCE(SUM(br.hits), 0) AS season_hits,
               COALESCE(SUM(br.singles), 0) AS season_1b,
               COALESCE(SUM(br.doubles), 0) AS season_2b,
               COALESCE(SUM(br.triples), 0) AS season_3b,
               COALESCE(SUM(br.hr), 0) AS season_hr,
               COALESCE(SUM(br.rbi), 0) AS season_rbi,
               COALESCE(SUM(br.bb), 0) AS season_bb,
               COALESCE(SUM(br.k), 0) AS season_k,
               COALESCE(SUM(br.dp), 0) AS season_dp,
               CASE WHEN SUM(br.ab) > 0
                    THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab), 3)
                    ELSE 0.0 END AS season_avg,
               CASE WHEN SUM(br.ab) > 0
                    THEN ROUND(CAST(SUM(br.singles)+SUM(br.doubles)*2+SUM(br.triples)*3+SUM(br.hr)*4 AS REAL)/SUM(br.ab), 3)
                    ELSE 0.0 END AS season_slg
        FROM players p
        LEFT JOIN batting_records br ON br.player_id = p.id
        WHERE p.is_active = 1
        GROUP BY p.id
        ORDER BY season_avg DESC, season_hits DESC, p.name ASC
    ''').fetchall()

    total_ab = sum(r['season_ab'] for r in rows)
    total_hits = sum(r['season_hits'] for r in rows)
    league_avg = round(total_hits / total_ab, 3) if total_ab > 0 else 0.300
    C = 4.0 # 표본 부족(타석 수 편차) 보정을 위한 의사 타수 (규정 타석 완충 계수)

    badges_map = get_all_player_badges(conn)

    result = []
    for r in rows:
        d = dict(r)
        pid = d['id']
        badges = badges_map.get(pid, {})
        d['condition_badge'] = badges.get('condition')
        d['growth_badge'] = badges.get('growth')
        ab = d['season_ab']
        hits = d['season_hits']
        hr = d['season_hr']
        rbi = d['season_rbi']

        # 타석 수(표본) 신뢰도 보정 타율 및 장타율 (Empirical Bayes Shrinkage)
        # 1타수 1안타(1.000) 등 표본이 적은 경우 리그 평균으로 자연스럽게 회귀 보정
        d['adj_avg'] = round((hits + C * league_avg) / (ab + C), 3) if (ab + C) > 0 else d['season_avg']
        d['adj_slg'] = round(((d['season_1b'] + d['season_2b']*2 + d['season_3b']*3 + d['season_hr']*4) + C * (league_avg * 1.5)) / (ab + C), 3) if (ab + C) > 0 else d['season_slg']

        # 표본 크기(타석수)와 실제 타격 생산력을 공정하게 반영한 전력 종합 점수
        d['rating'] = round(
            (d['adj_avg'] * 120) + 
            (d['adj_slg'] * 25) + 
            (hr * 8) + 
            (rbi * 3) + 
            (hits * 3) + 
            min(ab, 10) * 1.5, 
            1
        )
        result.append(d)
    return result

def assign_batting_order(players):
    """
    야구 전술적 타순 배정 (1번~N번):
    타석 수(표본 신뢰도)와 누적 성적(안타·홈런·타점)을 함께 고려하여 배정
    1번 (리드오프): 출루/타율 높은 타자 (테이블세터)
    2번 (작전/연결): 컨택 우수 타자 (테이블세터)
    3번 (팀 최고타자): 다수 타석에서 검증된 팀 최고 타자 (안타수 및 보정타율)
    4번 (거포 클린업): 팀 내 최고 홈런/장타율/타점 해결사
    5번 (해결사 클린업): 득점 찬스 클러치 히터
    6~7번: 하위타선 연결
    8~N번: 하위타선 및 신규 게스트
    """
    remaining = list(players)
    n = len(remaining)
    if n == 0:
        return []
    lineup = [None] * n

    def pop_best(candidates, key_fn, pool=None):
        active_pool = [c for c in pool if c in candidates] if pool else candidates
        if not active_pool:
            active_pool = candidates
        best_p = max(active_pool, key=key_fn)
        candidates.remove(best_p)
        return best_p

    # 4번 거포: 홈런, 타점, 장타력 (실제 장타 생산력 검증 타자 우선)
    if n >= 4:
        power_pool = [c for c in remaining if not c.get('is_guest') and (c.get('season_hr', 0) > 0 or c.get('season_rbi', 0) >= 2)]
        p4 = pop_best(remaining, lambda p: (p.get('season_hr', 0) * 15 + p.get('season_rbi', 0) * 4 + p.get('adj_slg', p.get('season_slg', 0)) * 10 + p.get('season_hits', 0) * 2), pool=power_pool)
        p4['role'] = '4번 거포 (클린업)'
        lineup[3] = p4

    # 3번 중심타자: 다수 타석에서 검증된 팀 최고 타자 (안타 수 2개 이상 또는 타석 3회 이상 검증 타자 우선)
    # 1타수 1안타(1.000) 등 표본이 부족한 선수가 3번에 배치되지 않도록 방지
    if len(remaining) > 0 and n >= 3:
        proven_3rd = [c for c in remaining if not c.get('is_guest') and c.get('season_hits', 0) >= 2]
        if not proven_3rd:
            proven_3rd = [c for c in remaining if not c.get('is_guest') and c.get('season_ab', 0) >= 3]
        p3 = pop_best(remaining, lambda p: (p.get('season_hits', 0) * 15 + p.get('adj_avg', p.get('season_avg', 0)) * 100 + min(p.get('season_ab', 0), 10) * 4), pool=proven_3rd)
        p3['role'] = '3번 중심타자 (최고타자)'
        lineup[2] = p3

    # 5번 해결사: 타점/장타 찬스 클러치
    if len(remaining) > 0 and n >= 5:
        p5 = pop_best(remaining, lambda p: (p.get('season_rbi', 0) * 3 + p.get('adj_slg', p.get('season_slg', 0)) * 8 + p.get('adj_avg', p.get('season_avg', 0)) * 20))
        p5['role'] = '5번 해결사 (클린업)'
        lineup[4] = p5

    # 1번 리드오프: 출루/타율 높은 발빠른 타자 (1타수 1안타 등 타격 센스 타자도 기용 가능)
    if len(remaining) > 0:
        p1 = pop_best(remaining, lambda p: (p.get('adj_avg', p.get('season_avg', 0)) * 20 + p.get('season_bb', 0) * 2 - p.get('season_k', 0) * 0.5))
        p1['role'] = '1번 리드오프 (테이블세터)'
        lineup[0] = p1

    # 2번 작전/연결: 컨택/작전
    if len(remaining) > 0 and n >= 2:
        p2 = pop_best(remaining, lambda p: (p.get('adj_avg', p.get('season_avg', 0)) * 20 - p.get('season_k', 0) * 0.5))
        p2['role'] = '2번 작전연결 (테이블세터)'
        lineup[1] = p2

    # 나머지 6번, 7번, 8번... N번: 전력 순서대로 배치 (기존 선수 우선)
    remaining_sorted = sorted(remaining, key=lambda p: (not p.get('is_guest', False), p.get('rating', 0), p.get('season_avg', 0)), reverse=True)
    idx_rem = 0
    for i in range(len(lineup)):
        if lineup[i] is None and idx_rem < len(remaining_sorted):
            p = remaining_sorted[idx_rem]
            idx_rem += 1
            order_num = i + 1
            if order_num <= 7:
                p['role'] = f'{order_num}번 하위타선 연결'
            else:
                p['role'] = f'{order_num}번 하위타선'
            lineup[i] = p

    for i, p in enumerate(lineup):
        p['order'] = i + 1

    return lineup

def build_team_split(attendee_names, target_teams=None, conn=None):
    if not target_teams:
        target_teams = ['World', 'Believers']
    close_conn = False
    if not conn:
        conn = get_db()
        close_conn = True

    try:
        all_players = get_players_with_season_stats(conn)
        player_map = {p['name'].strip(): p for p in all_players}

        if all_players:
            avg_rating = round(sum(p['rating'] for p in all_players) / len(all_players), 1)
            avg_batting = round(sum(p['season_avg'] for p in all_players) / len(all_players), 3)
        else:
            avg_rating = 25.0
            avg_batting = 0.250

        attendees = []
        seen = set()
        for name in attendee_names:
            clean = name.strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            if clean in player_map:
                attendees.append(dict(player_map[clean]))
            else:
                attendees.append({
                    'id': 0,
                    'name': clean,
                    'team': 'Guest',
                    'is_active': 1,
                    'games_count': 0,
                    'season_ab': 0,
                    'season_hits': 0,
                    'season_hr': 0,
                    'season_rbi': 0,
                    'season_avg': avg_batting,
                    'season_slg': avg_batting,
                    'rating': avg_rating,
                    'is_guest': True,
                    'condition_badge': {
                        'text': '첫 출전',
                        'icon': 'fa-solid fa-sparkles',
                        'emoji': '✨',
                        'class': 'bg-light text-primary border',
                        'desc': '이번 경기 첫 출전 게스트'
                    },
                    'growth_badge': {
                        'text': '비밀 병기',
                        'icon': 'fa-solid fa-wand-magic-sparkles',
                        'emoji': '🔮',
                        'class': 'bg-primary-subtle text-primary border border-primary',
                        'desc': '경기의 판도를 바꿀 수 있는 비밀 병기!'
                    }
                })

        if not attendees:
            return {'teams': {t: [] for t in target_teams}, 'summaries': {}, 'total_attendees': 0}

        sorted_players = sorted(attendees, key=lambda x: (x['rating'], x['season_avg']), reverse=True)
        num_teams = len(target_teams)
        teams = {t: [] for t in target_teams}

        for idx, p in enumerate(sorted_players):
            round_idx = idx // num_teams
            pick_in_round = idx % num_teams
            if round_idx % 2 == 1:
                pick_in_round = num_teams - 1 - pick_in_round
            assigned_team = target_teams[pick_in_round]
            p_copy = dict(p)
            p_copy['team'] = assigned_team
            teams[assigned_team].append(p_copy)

        # 다수 팀(2팀, 4팀 등) 전력 밸런싱 최적화 (Multi-team Swap Optimization)
        # 팀 간 선수 1인당 평균 전력 점수(Rating) 편차를 최소화하도록 팀 간 선수 스왑 반복
        improved = True
        iterations = 0
        while improved and iterations < 35:
            iterations += 1
            improved = False

            counts = {t: len(teams[t]) for t in target_teams}
            sums = {t: sum(p['rating'] for p in teams[t]) for t in target_teams}
            avgs = {t: (sums[t] / counts[t]) if counts[t] > 0 else 0.0 for t in target_teams}

            mean_avg = sum(avgs.values()) / num_teams if num_teams > 0 else 0.0
            curr_loss = sum((avgs[t] - mean_avg)**2 for t in target_teams)

            best_imp = 0
            best_swap = None

            for i in range(num_teams):
                for j in range(i + 1, num_teams):
                    tA, tB = target_teams[i], target_teams[j]
                    if not teams[tA] or not teams[tB]:
                        continue
                    for idxA, pA in enumerate(teams[tA]):
                        for idxB, pB in enumerate(teams[tB]):
                            new_sums = dict(sums)
                            new_sums[tA] = sums[tA] - pA['rating'] + pB['rating']
                            new_sums[tB] = sums[tB] - pB['rating'] + pA['rating']

                            new_avgs = {t: new_sums[t] / counts[t] for t in target_teams}
                            new_loss = sum((new_avgs[t] - mean_avg)**2 for t in target_teams)

                            imp = curr_loss - new_loss
                            if imp > best_imp + 0.0001:
                                best_imp = imp
                                best_swap = (tA, idxA, tB, idxB)

            if best_swap:
                tA, idxA, tB, idxB = best_swap
                pA = teams[tA][idxA]
                pB = teams[tB][idxB]
                pA['team'] = tB
                pB['team'] = tA
                teams[tA][idxA] = pB
                teams[tB][idxB] = pA
                improved = True

        result_teams = {}
        team_summaries = {}
        for t_name, player_list in teams.items():
            if not player_list:
                result_teams[t_name] = []
                team_summaries[t_name] = {'count': 0, 'avg': 0.0, 'rating': 0.0, 'total_hits': 0, 'total_hr': 0}
                continue

            lineup = assign_batting_order(player_list)
            result_teams[t_name] = lineup
            team_avg = round(sum(p['season_avg'] for p in player_list) / len(player_list), 3)
            team_rating = round(sum(p['rating'] for p in player_list), 1)
            team_summaries[t_name] = {
                'count': len(player_list),
                'avg': team_avg,
                'rating': team_rating,
                'total_hits': sum(p.get('season_hits', 0) for p in player_list),
                'total_hr': sum(p.get('season_hr', 0) for p in player_list),
            }

        return {
            'teams': result_teams,
            'summaries': team_summaries,
            'total_attendees': len(attendees)
        }
    finally:
        if close_conn:
            conn.close()

@app.route('/api/team-builder/split', methods=['POST'])
def api_team_split():
    data = request.get_json() or {}
    raw_attendees = data.get('attendees', [])
    teams = data.get('teams', ['World', 'Believers'])
    
    clean_attendees = []
    if isinstance(raw_attendees, str):
        import re
        lines = re.split(r'[\r\n,]+', raw_attendees)
        for line in lines:
            c = re.sub(r'^[0-9]+[\.\)\:\-\s]*', '', line.strip()).strip()
            if c:
                clean_attendees.append(c)
    elif isinstance(raw_attendees, list):
        for item in raw_attendees:
            if isinstance(item, str):
                import re
                c = re.sub(r'^[0-9]+[\.\)\:\-\s]*', '', item.strip()).strip()
                if c:
                    clean_attendees.append(c)
            elif isinstance(item, dict) and 'name' in item:
                clean_attendees.append(str(item['name']).strip())

    conn = get_db()
    try:
        result = build_team_split(clean_attendees, teams, conn)
        return jsonify({'ok': True, 'data': result})
    except Exception as e:
        return jsonify({'ok': False, 'err': str(e)}), 500
    finally:
        conn.close()

# ─────────────────────────────────────────────
# 라인업 드래프트 서버 동기화 & Lock/Unlock API
# ─────────────────────────────────────────────
@app.route('/api/match/draft', methods=['GET'])
def api_get_match_draft():
    conn = get_db()
    row = conn.execute('SELECT * FROM active_match_draft WHERE id = 1').fetchone()
    conn.close()
    if not row:
        return jsonify({'ok': True, 'draft': None})
    d = dict(row)
    for k in ('setup_data', 'attendees_data', 'split_result'):
        if d.get(k) and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except Exception:
                pass
    return jsonify({'ok': True, 'draft': d})

@app.route('/api/match/draft/lock', methods=['POST'])
@admin_required
def api_lock_match_draft():
    data = request.get_json() or {}
    match_type = data.get('match_type', '2teams')
    game_date = data.get('game_date', date.today().isoformat())
    game_number = data.get('game_number', 1)
    location = data.get('location', '스크린야구장')
    notes = data.get('notes', '')
    
    setup_data = data.get('setup_data')
    if isinstance(setup_data, (list, dict)):
        setup_data = json.dumps(setup_data, ensure_ascii=False)
    
    attendees_data = data.get('attendees_data')
    if isinstance(attendees_data, (list, dict, set)):
        attendees_data = json.dumps(list(attendees_data), ensure_ascii=False)

    split_result = data.get('split_result')
    if isinstance(split_result, (list, dict)):
        split_result = json.dumps(split_result, ensure_ascii=False)

    conn = get_db()
    try:
        conn.execute('''
            INSERT OR REPLACE INTO active_match_draft
            (id, is_locked, match_type, game_date, game_number, location, notes,
             setup_data, attendees_data, split_result, locked_at, updated_at)
            VALUES (1, 1, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'), datetime('now', 'localtime'))
        ''', (match_type, game_date, game_number, location, notes, setup_data, attendees_data, split_result))
        conn.commit()
        return jsonify({'ok': True, 'msg': '🔒 라인업이 확정 및 잠금되었습니다. 모든 기기에 즉시 동기화됩니다.'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'err': str(e)}), 500
    finally:
        conn.close()

@app.route('/api/match/draft/unlock', methods=['POST'])
@admin_required
def api_unlock_match_draft():
    conn = get_db()
    try:
        conn.execute('''
            UPDATE active_match_draft
            SET is_locked = 0, updated_at = datetime('now', 'localtime')
            WHERE id = 1
        ''')
        conn.commit()
        return jsonify({'ok': True, 'msg': '🔓 라인업 잠금이 해제되었습니다. 이제 팀 구성 및 타순 수정이 가능합니다.'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'err': str(e)}), 500
    finally:
        conn.close()

@app.route('/api/match/draft/reset', methods=['POST'])
@admin_required
def api_reset_match_draft():
    conn = get_db()
    try:
        conn.execute('DELETE FROM active_match_draft WHERE id = 1')
        conn.commit()
        return jsonify({'ok': True, 'msg': '라인업 드래프트가 초기화되었습니다. 새로운 경기를 구성할 수 있습니다.'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'err': str(e)}), 500
    finally:
        conn.close()

@app.route('/game/new')
@admin_required
def game_new():
    conn = get_db()
    players = get_players_with_season_stats(conn)
    game_count = conn.execute('SELECT COUNT(*) FROM games').fetchone()[0]
    draft_row = conn.execute('SELECT * FROM active_match_draft WHERE id = 1').fetchone()
    active_draft = None
    if draft_row:
        active_draft = dict(draft_row)
        for k in ('setup_data', 'attendees_data', 'split_result'):
            if active_draft.get(k) and isinstance(active_draft[k], str):
                try:
                    active_draft[k] = json.loads(active_draft[k])
                except Exception:
                    pass
    conn.close()
    return render_template('game_input.html',
        players=players, today=date.today().isoformat(),
        next_num=game_count+1, edit_game=None, edit_records=[],
        active_draft=active_draft)

@app.route('/game/<int:gid>/edit')
@admin_required
def game_edit(gid):
    conn = get_db()
    game = conn.execute('SELECT * FROM games WHERE id=?', (gid,)).fetchone()
    if not game:
        conn.close()
        flash('수정할 경기 정보를 찾을 수 없습니다.', 'danger')
        return redirect(url_for('history'))
    
    t1, t2 = 'World', 'Believers'
    if game['score_details']:
        try:
            sd = json.loads(game['score_details'])
            if 'scoreboard' in sd and sd['scoreboard'].get('teams'):
                t1 = sd['scoreboard']['teams'][0].get('name', 'World')
                t2 = sd['scoreboard']['teams'][1].get('name', 'Believers')
            elif isinstance(sd, dict):
                keys = [k for k in sd.keys() if k != 'scoreboard']
                if len(keys) >= 2:
                    t1, t2 = keys[0], keys[1]
        except Exception:
            pass

    players = get_players_with_season_stats(conn)
    recs = conn.execute('''
        SELECT br.*, p.name, p.title, p.team AS player_default_team
        FROM batting_records br JOIN players p ON p.id=br.player_id
        WHERE br.game_id=? 
        ORDER BY 
            CASE 
                WHEN br.team = ? THEN 1 
                WHEN br.team = ? THEN 2 
                ELSE 3 
            END,
            br.batting_order ASC, 
            br.id ASC
    ''', (gid, t1, t2)).fetchall()
    conn.close()

    return render_template('game_input.html',
        players=players, today=game['game_date'],
        next_num=game['game_number'],
        edit_game=dict(game),
        edit_records=[dict(r) for r in recs])

@app.route('/game/save', methods=['POST'])
@admin_required
def game_save():
    data = request.get_json()
    if not data:
        return jsonify({'ok':False,'err':'데이터 없음'}), 400
    conn = get_db()
    try:
        c = conn.cursor()
        edit_gid = data.get('edit_game_id')
        match_type = data.get('match_type', '2teams')
        score_details = data.get('score_details', '')

        if edit_gid:
            gid = int(edit_gid)
            c.execute('''UPDATE games 
                         SET game_date=?, game_number=?, location=?, world_score=?, believers_score=?, notes=?, match_type=?, score_details=?
                         WHERE id=?''',
                (data.get('game_date'), data.get('game_number'),
                 data.get('location','스크린야구장'),
                 data.get('world_score'), data.get('believers_score'),
                 data.get('notes',''), match_type, score_details, gid))
            c.execute('DELETE FROM batting_records WHERE game_id=?', (gid,))
        else:
            c.execute('''INSERT INTO games(game_date,game_number,location,world_score,believers_score,notes,match_type,score_details)
                         VALUES(?,?,?,?,?,?,?,?)''',
                (data.get('game_date'), data.get('game_number'),
                 data.get('location','스크린야구장'),
                 data.get('world_score'), data.get('believers_score'),
                 data.get('notes',''), match_type, score_details))
            gid = c.lastrowid

        for rec in data.get('records',[]):
            pname = str(rec.get('name') or '').strip()
            pid = rec.get('player_id')
            if not pname and not pid:
                continue
            
            # Always resolve by player name first if provided to prevent stale player_id mismatches
            if pname:
                c.execute('SELECT id FROM players WHERE name = ?', (pname,))
                found = c.fetchone()
                if found:
                    pid = found[0]
                else:
                    c.execute('INSERT INTO players (name, team) VALUES (?, ?)', (pname, rec.get('team', 'World')))
                    pid = c.lastrowid
            elif pid:
                c.execute('SELECT name FROM players WHERE id = ?', (pid,))
                found = c.fetchone()
                if not found:
                    continue

            innings = [rec.get(f'inn{i}') for i in range(1,14)]
            st = calc_stats(innings)
            c.execute('''INSERT INTO batting_records
                (game_id,player_id,team,batting_order,
                 inn1,inn2,inn3,inn4,inn5,inn6,inn7,inn8,inn9,inn10,inn11,inn12,inn13,
                 ab,hits,singles,doubles,triples,hr,rbi,bb,k,out_count,dp,avg,slg,obp)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (gid, pid, rec['team'], rec.get('order',0),
                 *innings,
                 st['ab'],st['hits'],st['singles'],st['doubles'],st['triples'],st['hr'],
                 rec.get('rbi',0), rec.get('bb',0),
                 st['k'],st['out'],st['dp'],st['avg'],st['slg'],st['obp']))
        
        # 경기 저장 성공 시 활성 라인업 드래프트 초기화 (새로운 경기를 위해)
        c.execute('DELETE FROM active_match_draft WHERE id = 1')
        conn.commit()
        return jsonify({'ok':True,'game_id':gid})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok':False,'err':str(e)}), 500
    finally:
        conn.close()

@app.route('/game/<int:gid>')
def game_detail(gid):
    conn = get_db()
    game = conn.execute('SELECT * FROM games WHERE id=?',(gid,)).fetchone()
    if not game: return redirect(url_for('history'))
    scoreboard = get_scoreboard_data(game, conn)

    t1, t2 = 'World', 'Believers'
    if scoreboard and scoreboard.get('teams') and len(scoreboard['teams']) >= 2:
        t1 = scoreboard['teams'][0].get('name', 'World')
        t2 = scoreboard['teams'][1].get('name', 'Believers')
    elif game['score_details']:
        try:
            sd = json.loads(game['score_details'])
            keys = [k for k in sd.keys() if k != 'scoreboard']
            if len(keys) >= 2:
                t1, t2 = keys[0], keys[1]
        except Exception:
            pass

    recs = conn.execute('''
        SELECT br.*, p.name, p.title, p.team AS player_default_team
        FROM batting_records br JOIN players p ON p.id=br.player_id
        WHERE br.game_id=? 
        ORDER BY 
            CASE 
                WHEN br.team = ? THEN 1 
                WHEN br.team = ? THEN 2 
                ELSE 3 
            END,
            br.batting_order ASC, 
            br.id ASC
    ''',(gid, t1, t2)).fetchall()
    conn.close()
    awards = calc_game_awards(gid)
    return render_template('game_detail.html', game=game, records=recs, awards=awards, scoreboard=scoreboard, fmt_date=fmt_date)

@app.route('/game/<int:gid>/scoreboard/save', methods=['POST'])
@admin_required
def game_scoreboard_save(gid):
    data = request.get_json() or {}
    teams_data = data.get('teams', [])
    note = data.get('note', '정규 전광판 경기')
    start_inn = int(data.get('start_inning', 4) or 4)
    played_inn = int(data.get('played_innings', 6) or 6)

    if not teams_data or len(teams_data) < 2:
        return jsonify({'ok': False, 'err': '최소 2팀의 스코어보드 데이터가 필요합니다.'}), 400

    conn = get_db()
    try:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (gid,)).fetchone()
        if not game:
            conn.close()
            return jsonify({'ok': False, 'err': '해당 경기를 찾을 수 없습니다.'}), 404

        # 기존 score_details 파싱
        existing_details = {}
        if game['score_details']:
            try:
                existing_details = json.loads(game['score_details'])
            except Exception:
                existing_details = {}

        # 각 팀의 scores 검증 및 r 합계 계산
        formatted_teams = []
        scores_by_team = {}
        for t in teams_data:
            t_name = str(t.get('name', '')).strip()
            raw_scores = t.get('scores', [])
            int_scores = []
            for s in raw_scores:
                try:
                    s_str = str(s).strip()
                    if s_str in ('-', '', 'null', 'None'):
                        int_scores.append('-')
                    else:
                        int_scores.append(int(s_str))
                except Exception:
                    int_scores.append('-')
            
            # 9이닝 보장
            while len(int_scores) < 9:
                int_scores.append('-')
            int_scores = int_scores[:9]

            # R 계산 (숫자 점수들의 합계 또는 직접 입력된 r)
            numeric_sum = sum(s for s in int_scores if isinstance(s, int))
            t_r = int(t.get('r')) if t.get('r') is not None and str(t.get('r')).isdigit() else numeric_sum

            scores_by_team[t_name] = t_r

            formatted_teams.append({
                'name': t_name,
                'team_name': t.get('team_name') or f"{t_name} 🔥" if t_name == 'Believers' else f"{t_name} ⚡",
                'badge_class': t.get('badge_class') or f"badge-{t_name.lower()}",
                'order': t.get('order', 'top'),
                'order_label': t.get('order_label', '초 (선공)' if len(formatted_teams) == 0 else '말 (후공)'),
                'scores': int_scores,
                'r': t_r,
                'h': int(t.get('h', 0) or 0),
                'e': int(t.get('e', 0) or 0),
                'hr': int(t.get('hr', 0) or 0),
                'is_winner': False
            })

        # 승패 결정
        if len(formatted_teams) >= 2:
            r0 = formatted_teams[0]['r']
            r1 = formatted_teams[1]['r']
            formatted_teams[0]['is_winner'] = r0 > r1
            formatted_teams[1]['is_winner'] = r1 > r0

        scoreboard_dict = {
            'innings_count': 9,
            'start_inning': start_inn,
            'played_innings': played_inn,
            'note': note,
            'teams': formatted_teams
        }

        # existing_details 에 scoreboard 객체 업데이트
        existing_details['scoreboard'] = scoreboard_dict
        # 2팀인 경우 팀별 점수도 동기화
        for tn, tr in scores_by_team.items():
            if tn in ('World', 'Believers', 'Faith', 'Grace'):
                existing_details[tn] = tr

        # World / Believers 점수 추출하여 games 컬럼 업데이트
        w_score = scores_by_team.get('World')
        b_score = scores_by_team.get('Believers')
        if w_score is None:
            w_score = formatted_teams[0]['r'] if formatted_teams[0]['name'] == 'World' else (formatted_teams[1]['r'] if formatted_teams[1]['name'] == 'World' else game['world_score'])
        if b_score is None:
            b_score = formatted_teams[0]['r'] if formatted_teams[0]['name'] == 'Believers' else (formatted_teams[1]['r'] if formatted_teams[1]['name'] == 'Believers' else game['believers_score'])

        new_details_str = json.dumps(existing_details, ensure_ascii=False)
        conn.execute('''
            UPDATE games
            SET score_details = ?, world_score = ?, believers_score = ?
            WHERE id = ?
        ''', (new_details_str, w_score, b_score, gid))
        conn.commit()
        return jsonify({'ok': True, 'msg': '전광판 점수가 성공적으로 저장되었습니다.'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'err': str(e)}), 500
    finally:
        conn.close()

@app.route('/game/<int:gid>/delete', methods=['POST'])
@admin_required
def game_delete(gid):
    conn = get_db()
    conn.execute('DELETE FROM games WHERE id=?',(gid,))
    conn.commit(); conn.close()
    flash('경기 기록이 삭제되었습니다.','success')
    return redirect(url_for('history'))

@app.route('/rankings')
def rankings():
    conn = get_db()
    sel_year = get_selected_year(conn)
    is_all = (sel_year == 'all')
    if is_all:
        games = conn.execute('SELECT * FROM games ORDER BY game_number DESC, id DESC').fetchall()
    else:
        games = conn.execute(
            'SELECT * FROM games WHERE substr(game_date, 1, 4) = ? ORDER BY game_number DESC, id DESC',
            (sel_year,)
        ).fetchall()
    
    game_id = request.args.get('game_id', 'all')
    team = request.args.get('team', 'all')
    
    selected_game = None
    awards = {}
    
    if game_id != 'all':
        try:
            gid = int(game_id)
            selected_game = conn.execute('SELECT * FROM games WHERE id = ?', (gid,)).fetchone()
            if not selected_game:
                game_id = 'all'
        except (ValueError, TypeError):
            game_id = 'all'

    if selected_game:
        awards = calc_game_awards(selected_game['id'])
        team_where = 'AND br.team = ?' if team != 'all' else ''
        params = [selected_game['id']]
        if team != 'all':
            params.append(team)

        rows = conn.execute(f'''
            SELECT p.id, p.name, p.title, p.team as default_team,
                   br.team, br.batting_order,
                   1 as games,
                   br.ab as tab, br.hits as th,
                   br.singles as t1b, br.doubles as t2b, br.triples as t3b,
                   br.hr as thr, br.rbi as trbi, br.k as tk, br.dp as tdp,
                   br.avg as savg, br.slg as sslg, br.obp as sobp,
                   br.game_id as last_game_id
            FROM batting_records br
            JOIN players p ON p.id = br.player_id
            WHERE br.game_id = ? {team_where}
            ORDER BY br.avg DESC, br.hits DESC, br.rbi DESC, br.ab DESC
        ''', params).fetchall()
    else:
        where = 'AND (p.team=? OR p.id IN (SELECT player_id FROM batting_records WHERE team=?))' if team != 'all' else ''
        params = [team, team] if team != 'all' else []
        year_join_cond = '' if is_all else 'AND substr(g.game_date, 1, 4) = ?'
        if not is_all:
            params = [sel_year] + params
        rows = conn.execute(f'''
            SELECT p.id, p.name, p.team, p.title,
                   (SELECT team FROM batting_records WHERE player_id=p.id ORDER BY game_id DESC LIMIT 1) recent_team,
                   COUNT(DISTINCT br.game_id) games,
                   SUM(br.ab) tab, SUM(br.hits) th,
                   SUM(br.singles) t1b, SUM(br.doubles) t2b, SUM(br.triples) t3b,
                   SUM(br.hr) thr, SUM(br.rbi) trbi, SUM(br.k) tk, SUM(br.dp) tdp,
                   CASE WHEN SUM(br.ab)>0
                        THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab),3) ELSE 0 END savg,
                   CASE WHEN SUM(br.ab)>0
                        THEN ROUND(CAST(SUM(br.singles)+SUM(br.doubles)*2+SUM(br.triples)*3+SUM(br.hr)*4 AS REAL)/SUM(br.ab),3) ELSE 0 END sslg,
                   CASE WHEN SUM(br.ab)>0
                        THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab),3) ELSE 0 END sobp,
                   MAX(br.game_id) last_game_id
            FROM players p
            JOIN batting_records br ON br.player_id=p.id
            JOIN games g ON g.id=br.game_id {year_join_cond}
            WHERE p.is_active=1 {where}
            GROUP BY p.id HAVING SUM(br.ab)>=1
            ORDER BY savg DESC, th DESC, tab DESC
        ''', params).fetchall()

    badges_map = get_all_player_badges(conn)
    players_list = []
    for r in rows:
        d = dict(r)
        pid = d['id']
        badges = badges_map.get(pid, {})
        d['condition_badge'] = badges.get('condition')
        d['growth_badge'] = badges.get('growth')

        # Calculate MVP points for both single game and cumulative season
        mvp_calc_row = {
            'ab': d.get('tab', 0) or 0,
            'hits': d.get('th', 0) or 0,
            'singles': d.get('t1b', 0) or 0,
            'doubles': d.get('t2b', 0) or 0,
            'triples': d.get('t3b', 0) or 0,
            'hr': d.get('thr', 0) or 0,
            'rbi': d.get('trbi', 0) or 0,
            'k': d.get('tk', 0) or 0,
            'dp': d.get('tdp', 0) or 0,
            'avg': d.get('savg', 0.0) or 0.0
        }
        d['mvp_pts'] = calc_mvp_points(mvp_calc_row)

        # 시즌 몸값(만원) 계산
        def _calc_mv(g_cnt, ab_cnt, h_cnt, hr_cnt, rbi_cnt, k_cnt):
            avg_val = (h_cnt / ab_cnt) if ab_cnt > 0 else 0.0
            sf = min(1.0, ab_cnt / 12.0)
            v = 1000 + g_cnt * 200 + h_cnt * 150 + hr_cnt * 400 + rbi_cnt * 150 + (avg_val * 3000) * sf - k_cnt * 50
            return int(max(1000, round(v / 100) * 100))

        _ab = d.get('tab', 0) or 0
        _games = d.get('games', 0) or 0
        _hits = d.get('th', 0) or 0
        _hr = d.get('thr', 0) or 0
        _rbi = d.get('trbi', 0) or 0
        _k = d.get('tk', 0) or 0
        d['market_value'] = _calc_mv(_games, _ab, _hits, _hr, _rbi, _k)
        d['value_diff'] = None

        # 누적 조회 시 직전 경기 대비 몸값 변화량 계산
        if not selected_game and _games >= 2 and d.get('last_game_id'):
            prev_row = conn.execute(f'''
                SELECT COUNT(DISTINCT br.game_id) g_cnt,
                       COALESCE(SUM(br.ab), 0) ab_cnt,
                       COALESCE(SUM(br.hits), 0) h_cnt,
                       COALESCE(SUM(br.hr), 0) hr_cnt,
                       COALESCE(SUM(br.rbi), 0) rbi_cnt,
                       COALESCE(SUM(br.k), 0) k_cnt
                FROM batting_records br
                JOIN games g ON g.id = br.game_id
                WHERE br.player_id = ? AND br.game_id != ?
                {'' if is_all else 'AND substr(g.game_date, 1, 4) = ?'}
            ''', (pid, d['last_game_id']) if is_all else (pid, d['last_game_id'], sel_year)).fetchone()
            if prev_row and prev_row['ab_cnt'] > 0:
                prev_mv = _calc_mv(prev_row['g_cnt'], prev_row['ab_cnt'], prev_row['h_cnt'], prev_row['hr_cnt'], prev_row['rbi_cnt'], prev_row['k_cnt'])
                d['value_diff'] = d['market_value'] - prev_mv

        # Single game award badge
        if selected_game and awards:
            d['award_badge'] = None
            if awards.get('mvp') and awards['mvp'].get('player_id') == pid:
                d['award_badge'] = {'emoji': '🏅', 'text': 'MVP', 'class': 'bg-warning text-dark'}
            elif awards.get('mip') and awards['mip'].get('player_id') == pid:
                d['award_badge'] = {'emoji': '✨', 'text': 'MIP', 'class': 'bg-success text-white'}
            elif awards.get('unsung') and awards['unsung'].get('player_id') == pid:
                d['award_badge'] = {'emoji': '🛡️', 'text': '언성히어로', 'class': 'bg-info text-dark'}
            elif awards.get('hustle') and awards['hustle'].get('player_id') == pid:
                d['award_badge'] = {'emoji': '🔥', 'text': '허슬', 'class': 'bg-danger text-white'}

        players_list.append(d)

    conn.close()
    return render_template('rankings.html', 
        players=players_list, 
        team_filter=team,
        games=games,
        selected_game_id=str(game_id),
        selected_game=selected_game,
        awards=awards)

@app.route('/history')
def history():
    conn = get_db()
    sel_year = get_selected_year(conn)
    if sel_year == 'all':
        raw_games = conn.execute('''
            SELECT g.*,
                   COUNT(DISTINCT CASE WHEN br.team='World' THEN br.player_id END) w_players,
                   COUNT(DISTINCT CASE WHEN br.team='Believers' THEN br.player_id END) b_players,
                   SUM(br.hits) total_hits, SUM(br.hr) total_hr
            FROM games g LEFT JOIN batting_records br ON br.game_id=g.id
            GROUP BY g.id ORDER BY g.game_date DESC, g.id DESC
        ''').fetchall()
    else:
        raw_games = conn.execute('''
            SELECT g.*,
                   COUNT(DISTINCT CASE WHEN br.team='World' THEN br.player_id END) w_players,
                   COUNT(DISTINCT CASE WHEN br.team='Believers' THEN br.player_id END) b_players,
                   SUM(br.hits) total_hits, SUM(br.hr) total_hr
            FROM games g LEFT JOIN batting_records br ON br.game_id=g.id
            WHERE substr(g.game_date, 1, 4) = ?
            GROUP BY g.id ORDER BY g.game_date DESC, g.id DESC
        ''', (sel_year,)).fetchall()
    conn.close()

    games = []
    for g in raw_games:
        gd = dict(g)
        aw = calc_game_awards(gd['id'])
        gd['mvp'] = aw.get('mvp') if aw else None
        games.append(gd)

    return render_template('history.html', games=games, fmt_date=fmt_date)

def calc_mvp_points(r):
    """
    [WBC 공인 경기 MVP 종합 활약도 점수 산정 공식]
    1. 타점 (득점 직접 기여 / 해결사 능력): +3.0점 (가장 중요)
    2. 홈런 (장타 & 득점): +3.5점
    3. 3루타: +2.5점
    4. 2루타: +1.8점
    5. 1루타(단타): +1.0점
    6. 타율 보너스 (안타 생산율): (타율 * 2.0)점
    7. 삼진(아웃 기여 감점): -0.5점
    8. 병살타(찬스 무산 감점): -1.0점
    """
    if not r or r['ab'] <= 0:
        return 0.0
    
    singles = r['singles'] if 'singles' in r.keys() else max(0, r['hits'] - (r['doubles'] or 0) - (r['triples'] or 0) - (r['hr'] or 0))
    doubles = r['doubles'] or 0
    triples = r['triples'] or 0
    hr = r['hr'] or 0
    rbi = r['rbi'] or 0
    avg = r['avg'] or 0.0
    k = r['k'] if 'k' in r.keys() else 0
    dp = r['dp'] if 'dp' in r.keys() else 0

    pts = (rbi * 3.0) + (hr * 3.5) + (triples * 2.5) + (doubles * 1.8) + (singles * 1.0) + (avg * 2.0) - (k * 0.5) - (dp * 1.0)
    return round(max(0.0, pts), 1)

def calc_game_awards(gid):
    """
    [WBC 경기별 명예의 전당 / 특별 시상 체계]
    1. 🏅 MVP (최우수 선수): 가중치 종합점수 1위
    2. ✨ MIP (Most Improved Player / 기량 발전상):
       - 이전 경기 누적 타율 대비 이번 경기 타율 상승 폭(+Δ)이 가장 큰 성장 선수
       - 단일 경기인 경우 비-MVP 중 최고 타율/출루 선수
    3. 🛡️ 언성 히어로 (Unsung Hero / 보이지 않는 영웅상):
       - 4번 타순 이상 하위 타선에서 묵묵히 득점과 찬스를 만든 알짜배기 비-MVP 선수
    4. 🔥 허슬 플레이어 (Hustle Player / 열정 투혼상):
       - 삼진 0개 및 최다 타석으로 끈질기게 인플레이를 만들어낸 투혼의 선수
    """
    conn = get_db()
    game = conn.execute('SELECT * FROM games WHERE id=?', (gid,)).fetchone()
    if not game:
        conn.close()
        return {}

    recs = conn.execute('''
        SELECT p.id as player_id, p.name, p.team, p.title,
               br.batting_order, br.ab, br.hits, br.singles, br.doubles,
               br.triples, br.hr, br.rbi, br.k, br.dp, br.avg, br.slg
        FROM batting_records br
        JOIN players p ON p.id = br.player_id
        WHERE br.game_id = ?
    ''', (gid,)).fetchall()

    rec_list = []
    for r in recs:
        rd = dict(r)
        rd['mvp_pts'] = calc_mvp_points(r)
        rec_list.append(rd)

    if not rec_list:
        conn.close()
        return {}

    # 1. MVP: 최고 활약점수 1위
    sorted_mvp = sorted([r for r in rec_list if r['ab'] > 0], key=lambda x: x['mvp_pts'], reverse=True)
    mvp = sorted_mvp[0] if sorted_mvp else None

    # 2. MIP (Most Improved Player / 기량 발전상)
    prior_games = conn.execute('''
        SELECT id FROM games 
        WHERE game_date < ? OR (game_date = ? AND id < ?)
        ORDER BY game_date ASC, id ASC
    ''', (game['game_date'], game['game_date'], gid)).fetchall()

    mip = None
    mip_reason = ""
    if prior_games:
        prior_gids = [g['id'] for g in prior_games]
        placeholders = ','.join('?' * len(prior_gids))
        prior_stats = conn.execute(f'''
            SELECT player_id, SUM(ab) pab, SUM(hits) phits
            FROM batting_records
            WHERE game_id IN ({placeholders})
            GROUP BY player_id
        ''', prior_gids).fetchall()
        p_dict = {p['player_id']: (p['phits'] / p['pab'] if p['pab'] > 0 else 0.0) for p in prior_stats}

        improvement_list = []
        for r in rec_list:
            if r['ab'] >= 2 and (not mvp or r['player_id'] != mvp['player_id']):
                p_avg = p_dict.get(r['player_id'], 0.0)
                diff = r['avg'] - p_avg
                improvement_list.append((diff, r, p_avg))
        if improvement_list:
            improvement_list.sort(key=lambda x: x[0], reverse=True)
            best_diff, best_r, p_avg = improvement_list[0]
            if best_diff > 0:
                mip = best_r
                mip_reason = f"이전 누적 대비 타율 +{best_diff:.3f} 대폭 상승! ({p_avg:.3f} → {best_r['avg']:.3f})"

    if not mip:
        non_mvp_cands = [r for r in rec_list if (not mvp or r['player_id'] != mvp['player_id']) and r['hits'] >= 1]
        if non_mvp_cands:
            non_mvp_cands.sort(key=lambda x: (x['avg'], x['hits']), reverse=True)
            mip = non_mvp_cands[0]
            mip_reason = f"놀라운 집중력과 정교한 타격 ({mip['ab']}타수 {mip['hits']}안타, 타율 {mip['avg']:.3f})"

    # 3. 언성 히어로 (Unsung Hero / 보이지 않는 영웅상)
    unsung_cands = [
        r for r in rec_list 
        if (r['batting_order'] or 1) >= 4 
        and (not mvp or r['player_id'] != mvp['player_id'])
        and (not mip or r['player_id'] != mip['player_id'])
        and (r['hits'] >= 1 or r['rbi'] >= 1)
    ]
    unsung = None
    unsung_reason = ""
    if unsung_cands:
        unsung_cands.sort(key=lambda x: (x['mvp_pts'], x['rbi'], x['hits']), reverse=True)
        unsung = unsung_cands[0]
        unsung_reason = f"하위 타선({unsung['batting_order']}번 타순) 알짜배기 활약 ({unsung['ab']}타수 {unsung['hits']}안타 {unsung['rbi']}타점)"
    else:
        remain = [r for r in sorted_mvp if (not mvp or r['player_id'] != mvp['player_id']) and (not mip or r['player_id'] != mip['player_id'])]
        if remain:
            unsung = remain[0]
            unsung_reason = f"팀을 위한 묵묵한 공헌 ({unsung['ab']}타수 {unsung['hits']}안타)"

    # 4. 허슬 플레이어 (Hustle Player / 열정 투혼상)
    hustle_cands = [
        r for r in rec_list
        if r['ab'] >= 3 and r['k'] == 0
        and (not mvp or r['player_id'] != mvp['player_id'])
        and (not mip or r['player_id'] != mip['player_id'])
        and (not unsung or r['player_id'] != unsung['player_id'])
    ]
    hustle = None
    hustle_reason = ""
    if hustle_cands:
        hustle_cands.sort(key=lambda x: (x['ab'], x['hits']), reverse=True)
        hustle = hustle_cands[0]
        hustle_reason = f"{hustle['ab']}타수 삼진 0개! 끈질긴 인플레이와 전력 배팅"
    else:
        # 삼진 0명이 없을 경우 최다 타수 및 최소 삼진 출전자
        fallback_hustle = [
            r for r in rec_list 
            if r['ab'] >= 1
            and (not mvp or r['player_id'] != mvp['player_id'])
            and (not mip or r['player_id'] != mip['player_id'])
            and (not unsung or r['player_id'] != unsung['player_id'])
        ]
        if fallback_hustle:
            fallback_hustle.sort(key=lambda x: (x['ab'], -x['k'], x['hits']), reverse=True)
            hustle = fallback_hustle[0]
            hustle_reason = f"{hustle['ab']}타수 적극 스윙! 끝까지 포기하지 않는 열정 투혼"

    for aw in [mvp, mip, unsung, hustle]:
        if aw:
            aw['honor_name'] = format_player_honorific(aw['name'], aw.get('title'))
            aw['display_name'] = format_player_display(aw['name'], aw.get('title'))

    conn.close()
    return {
        'mvp': mvp,
        'mip': mip,
        'mip_reason': mip_reason,
        'unsung': unsung,
        'unsung_reason': unsung_reason,
        'hustle': hustle,
        'hustle_reason': hustle_reason
    }

@app.route('/sns')
@app.route('/sns/<int:gid>')
def sns_page(gid=None):
    conn = get_db()
    games = conn.execute('SELECT * FROM games ORDER BY game_date DESC LIMIT 30').fetchall()
    sel = None; recs = []; mvp_cands = []; hr_list = []; rbi_list = []; awards = {}
    if not gid and games:
        gid = games[0]['id']

    if gid:
        sel = conn.execute('SELECT * FROM games WHERE id=?',(gid,)).fetchone()
        raw_recs = conn.execute('''
            SELECT p.name,p.title,br.team,br.ab,br.hits,br.singles,br.doubles,
                   br.triples,br.hr,br.rbi,br.avg,br.slg,br.k,br.dp,br.batting_order
            FROM batting_records br JOIN players p ON p.id=br.player_id
            WHERE br.game_id=? ORDER BY br.rbi DESC, br.hits DESC, br.avg DESC
        ''',(gid,)).fetchall()

        recs = []
        for r in raw_recs:
            rd = dict(r)
            rd['mvp_pts'] = calc_mvp_points(r)
            recs.append(rd)

        # 타율 기준 순위 정렬 (동률시 안타수 > 타수 > 타점 > 홈런 > MVP점수 순)
        recs = sorted(
            [r for r in recs if r['ab'] > 0],
            key=lambda x: (x.get('avg', 0.0), x.get('hits', 0), x.get('ab', 0), x.get('rbi', 0), x.get('hr', 0), x.get('mvp_pts', 0.0)),
            reverse=True
        ) + [r for r in recs if r.get('ab', 0) <= 0]
        mvp_cands = sorted([r for r in recs if r['ab'] > 0], key=lambda x: x['mvp_pts'], reverse=True)[:5]
        hr_list   = sorted([r for r in recs if r['hr'] > 0], key=lambda x: -x['hr'])
        rbi_list  = sorted([r for r in recs if r['rbi'] > 0], key=lambda x: -x['rbi'])
        awards    = calc_game_awards(gid)

    # 시즌 종합 MVP 후보 계산 (시즌 종합 모드용)
    season_cands_raw = conn.execute('''
        SELECT p.name, p.team, p.title,
               COUNT(DISTINCT br.game_id) games,
               SUM(br.ab) ab, SUM(br.hits) hits,
               SUM(br.singles) singles, SUM(br.doubles) doubles, SUM(br.triples) triples,
               SUM(br.hr) hr, SUM(br.rbi) rbi, SUM(br.k) k, SUM(br.dp) dp,
               CASE WHEN SUM(br.ab)>0 THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab),3) ELSE 0 END avg
        FROM players p
        JOIN batting_records br ON br.player_id=p.id
        WHERE p.is_active=1
        GROUP BY p.id HAVING SUM(br.ab)>=1
    ''').fetchall()

    season_cands = []
    for r in season_cands_raw:
        rd = dict(r)
        rd['mvp_pts'] = calc_mvp_points(rd)
        season_cands.append(rd)
    season_mvp_cands = sorted(season_cands, key=lambda x: (x['mvp_pts'], x['avg'], x['hits']), reverse=True)[:5]

    conn.close()
    initial_sns_data = generate_sns_payload({'data_mode': 'single', 'game_id': gid})
    return render_template('sns.html',
        games=games, sel=sel, records=recs,
        mvp_cands=mvp_cands, season_mvp_cands=season_mvp_cands,
        hr_list=hr_list, rbi_list=rbi_list,
        awards=awards, gid=gid, fmt_date=fmt_date,
        initial_sns_data=initial_sns_data)

@app.route('/api/sns/generate', methods=['POST'])
def sns_generate():
    d = request.get_json() or {}
    return jsonify(generate_sns_payload(d))

def format_rank_stat_line(r):
    parts = [f"타율 {r.get('avg', '.000')}"]
    if r.get('hr', 0) > 0:
        parts.append(f"홈런 {r['hr']}")
    if r.get('rbi', 0) > 0:
        parts.append(f"타점 {r['rbi']}")
    return ", ".join(parts)

def generate_sns_payload(d=None):
    d = d or {}
    data_mode = d.get('data_mode', 'single') # 'single' (회차별) or 'season' (시즌종합)
    gid = d.get('game_id')
    mvp = d.get('mvp', '').strip()

    # 사용자 정의 홍보/광고/모집 및 일정 파라미터 공통 (첨부 레퍼런스 이미지 기준 기본값)
    recruitment_title = d.get('recruitment_title', '').strip() or "선수 모집중"
    target_audience = d.get('target_audience', '').strip() or "세계로교회 남전도회 회원"

    raw_bullets = d.get('recruitment_bullets')
    if isinstance(raw_bullets, list):
        bullets = [b.strip() for b in raw_bullets if b and b.strip()]
    elif isinstance(raw_bullets, str):
        bullets = [b.strip() for b in raw_bullets.split('\n') if b.strip()]
    else:
        bullets = []

    if not bullets:
        bullets = [
            "운동 좋아하거나 못해도 환영",
            "즐거운 교제로 함께해요",
            "육아 아빠 언제든 환영",
            "회비 : 경기참석시 1만원"
        ]

    next_meetup = d.get('next_meetup', '').strip() or "- 매월 2째주 주일 17시 정기모임 (시즌경기)"
    caution_box = d.get('caution_box', '').strip() or "※ 단, 10월 시즌경기는 10월 4일(주일) 17:00 진행!"
    apply_url = d.get('apply_url', '').strip() or "wbcclub.pythonanywhere.com"
    band_url = d.get('band_url', '').strip() or "band.us/@wbc"
    contact_info = d.get('contact_info', '').strip() or "이주호집사 010-3485-2419"
    bullets_prompt_text = "\n".join([f"  - {b}" for b in bullets])
    bullets_msg_text = "\n".join([f"• {b}" for b in bullets])

    conn = get_db()

    # ─────────────────────────────────────────────
    # [모드 A] 시즌 종합 분석 데이터 모드
    # ─────────────────────────────────────────────
    if data_mode == 'season':
        all_games = conn.execute('SELECT * FROM games ORDER BY game_date ASC, id ASC').fetchall()
        total_games_count = len(all_games)

        # 팀 상대 전적 계산
        w_wins = 0; b_wins = 0; ties = 0
        w_runs = 0; b_runs = 0
        for g in all_games:
            ws = g['world_score'] if g['world_score'] is not None else 0
            bs = g['believers_score'] if g['believers_score'] is not None else 0
            w_runs += ws; b_runs += bs
            if ws > bs: w_wins += 1
            elif bs > ws: b_wins += 1
            else: ties += 1

        team_stats = conn.execute('''
            SELECT team, SUM(ab) tab, SUM(hits) th, SUM(hr) thr, SUM(rbi) trbi
            FROM batting_records GROUP BY team
        ''').fetchall()
        t_map = {row['team']: dict(row) for row in team_stats}

        b_tab = t_map.get('Believers', {}).get('tab', 0)
        b_th = t_map.get('Believers', {}).get('th', 0)
        b_thr = t_map.get('Believers', {}).get('thr', 0)
        b_avg_val = (b_th / b_tab) if b_tab > 0 else 0.0
        b_avg = f"{b_avg_val:.3f}"

        w_tab = t_map.get('World', {}).get('tab', 0)
        w_th = t_map.get('World', {}).get('th', 0)
        w_thr = t_map.get('World', {}).get('thr', 0)
        w_avg_val = (w_th / w_tab) if w_tab > 0 else 0.0
        w_avg = f"{w_avg_val:.3f}"

        b_obj = {
            'name': 'Believers', 'wins': b_wins, 'losses': w_wins, 'ties': ties,
            'runs': b_runs, 'hits': b_th, 'hr': b_thr, 'avg': b_avg
        }
        w_obj = {
            'name': 'World', 'wins': w_wins, 'losses': b_wins, 'ties': ties,
            'runs': w_runs, 'hits': w_th, 'hr': w_thr, 'avg': w_avg
        }

        if b_wins > w_wins or (b_wins == w_wins and b_runs > w_runs):
            lead_team = b_obj; trail_team = w_obj; is_tied = False
        elif w_wins > b_wins or (b_wins == w_wins and w_runs > b_runs):
            lead_team = w_obj; trail_team = b_obj; is_tied = False
        else:
            lead_team = b_obj; trail_team = w_obj; is_tied = True

        win_subtitle = f"{lead_team['name']} LEADS! {lead_team['wins']}승 {lead_team['losses']}패 (득실 {lead_team['runs']}:{trail_team['runs']})" if not is_tied else f"시즌 전적 동률! {b_wins}승 {ties}무 {w_wins}패 (총 {b_runs}:{w_runs})"

        # 선수 시즌 누적 기록 조회
        season_players = conn.execute('''
            SELECT p.id, p.name, p.team, p.title,
                   COUNT(DISTINCT br.game_id) games,
                   SUM(br.ab) ab, SUM(br.hits) hits,
                   SUM(br.singles) singles, SUM(br.doubles) doubles, SUM(br.triples) triples,
                   SUM(br.hr) hr, SUM(br.rbi) rbi, SUM(br.k) k, SUM(br.dp) dp,
                   CASE WHEN SUM(br.ab)>0 THEN ROUND(CAST(SUM(br.hits) AS REAL)/SUM(br.ab),3) ELSE 0 END avg
            FROM players p
            JOIN batting_records br ON br.player_id=p.id
            WHERE p.is_active=1
            GROUP BY p.id HAVING SUM(br.ab)>=1
        ''').fetchall()
        conn.close()

        season_recs = []
        for r in season_players:
            rd = dict(r)
            rd['mvp_pts'] = calc_mvp_points(rd)
            season_recs.append(rd)

        # MVP 추천용 종합점수 순 정렬
        sorted_season_mvp = sorted(season_recs, key=lambda x: (x['mvp_pts'], x['avg'], x['hits']), reverse=True)

        # 순위표용 타율 기준 시즌 순위 정렬 (동률시 안타수 > 타수 > 홈런 > 타점 > MVP점수 순)
        sorted_season = sorted(
            [r for r in season_recs if r['ab'] > 0],
            key=lambda x: (x.get('avg', 0.0), x.get('hits', 0), x.get('ab', 0), x.get('hr', 0), x.get('rbi', 0), x.get('mvp_pts', 0.0)),
            reverse=True
        ) + [r for r in season_recs if r.get('ab', 0) <= 0]

        mvp_row = None
        if mvp:
            for r in sorted_season_mvp:
                if r['name'] == mvp:
                    mvp_row = r; break
        if not mvp_row and sorted_season_mvp:
            mvp_row = sorted_season_mvp[0]

        mvp_name = mvp_row['name'] if mvp_row else (mvp or '—')
        mvp_title = mvp_row.get('title', '') if mvp_row else ''
        mvp_honor = format_player_honorific(mvp_name, mvp_title) if mvp_name != '—' else '—'
        mvp_stats_line = f"{mvp_row['mvp_pts']}점 / {mvp_row['ab']}타수 {mvp_row['hits']}안타 {mvp_row['rbi']}타점 {mvp_row['hr']}홈런" if mvp_row else "—"
        mvp_info = {
            'name': mvp_name,
            'title': mvp_title,
            'team': mvp_row['team'] if mvp_row else 'W.B.C',
            'mvp_pts': mvp_row.get('mvp_pts', 0) if mvp_row else 0,
            'ab': mvp_row.get('ab', 0) if mvp_row else 0,
            'hits': mvp_row.get('hits', 0) if mvp_row else 0,
            'rbi': mvp_row.get('rbi', 0) if mvp_row else 0,
            'hr': mvp_row.get('hr', 0) if mvp_row else 0,
            'avg': f"{mvp_row['avg']:.3f}" if (mvp_row and mvp_row.get('ab', 0) > 0) else ".000",
            'stats_line': mvp_stats_line
        }

        top6 = []
        for i, r in enumerate(sorted_season[:6]):
            top6.append({
                'rank': i + 1,
                'name': r['name'],
                'title': r.get('title', ''),
                'display_name': format_player_display(r['name'], r.get('title')),
                'team': r['team'],
                'avg': f"{r['avg']:.3f}" if r['ab'] > 0 else ".000",
                'hr': r['hr'],
                'rbi': r['rbi'],
                'hits': r['hits'],
                'ab': r['ab'],
                'mvp_pts': r['mvp_pts'],
                'is_mvp': (r['name'] == mvp_name)
            })

        ranking_table = []
        for i, r in enumerate(sorted_season):
            ranking_table.append({
                'rank': i + 1,
                'name': r['name'],
                'title': r.get('title', ''),
                'team': r['team'],
                'avg': f"{r['avg']:.3f}" if r['ab'] > 0 else ".000",
                'hr': r['hr'],
                'rbi': r['rbi'],
                'hits': r['hits'],
                'ab': r['ab'],
                'k': r.get('k', 0),
                'mvp_pts': r['mvp_pts'],
                'is_mvp': (r['name'] == mvp_name),
                'special_award': "👑 시즌 MVP" if (r['name'] == mvp_name) else ""
            })

        dstr = f"2026 시즌 누적 결산 (총 {total_games_count}경기)"
        gnum = "시즌종합"

        ranks_prompt_lines = []
        for i, r in enumerate(top6):
            mvp_badge = " [MVP]" if r['is_mvp'] else ""
            stat_summary = format_rank_stat_line(r)
            if i == 0:
                ranks_prompt_lines.append(f"  - 1위 row in gold highlight: {r['name']}   {stat_summary}{mvp_badge}")
            else:
                ranks_prompt_lines.append(f"  - {i+1}위: {r['name']}   {stat_summary}{mvp_badge}")
        ranks_prompt_text = "\n".join(ranks_prompt_lines) if ranks_prompt_lines else "  - 1위: 기록 대기중"

        lead_stats_str = f"{lead_team['wins']} {lead_team['losses']} {lead_team['ties']} {lead_team['runs']} {lead_team['hits']} {lead_team['hr']} {lead_team['avg']}"
        trail_stats_str = f"{trail_team['wins']} {trail_team['losses']} {trail_team['ties']} {trail_team['runs']} {trail_team['hits']} {trail_team['hr']} {trail_team['avg']}"

        left_sec_title = "SEASON SUMMARY"
        center_sec_title = "SEASON LEADERS & MVP"
        right_sec_title = "JOIN THE CLUB"

        p1_name = top6[0]['name'] if top6 else '—'
        p2_name = top6[1]['name'] if len(top6) > 1 else '—'
        p3_name = top6[2]['name'] if len(top6) > 2 else '—'

        ai_prompt = f"""Create a Korean baseball championship season results announcement graphic in a 4:3 aspect ratio with an ultra-dramatic sports broadcast television aesthetic on a deep navy blue background. The layout must be divided into THREE distinct vertical sections with subtle glowing dividers, labeled '{left_sec_title}', '{center_sec_title}', '{right_sec_title}' at the top, and a full-width bottom footer.

**SECTION 1 (LEFT) — '{left_sec_title}':**
- Top header line: '{left_sec_title}'
- Bold large 3D title: "2026 W.B.C. 시즌 종합 결산" stacked in 3-4 lines with white and gold/cream metallic 3D text
- Crossed wooden baseball bats behind the title with a photorealistic baseball in the center
- Bright stadium floodlights illuminating the scene from upper corners with volumetric light rays
- Date badge/ribbon: "{dstr}"
- Subtitle line: "{win_subtitle}"
- Mini baseball scoreboard at the bottom showing season standings table columns: TEAM, W, L, D, R, H, HR, AVG:
  - {lead_team['name']}: {lead_stats_str} (highlighted gold winner row)
  - {trail_team['name']}: {trail_stats_str}

**SECTION 2 (CENTER) — '{center_sec_title}':**
- Top header line: '{center_sec_title}'
- 3-tier podium graphic at the top with gold/silver/bronze medals (🥇 1위, 🥈 2위, 🥉 3위) displaying season leader names: 1위 {p1_name}, 2위 {p2_name}, 3위 {p3_name}
- Vertical rank list with rounded rectangle white capsule rows for each rank (1위 through 6위). Each row displays the rank badge, player name, and their batting stats directly next to the name left-aligned in a clean, consistent vertical column across all rows:
{ranks_prompt_text}
  - A shiny gold circular "MVP" ribbon seal attached to the right side of the MVP row
- MVP summary block at bottom with a crown icon: "시즌 종합 MVP : {mvp_name} ({mvp_info['team']})" and stats line "{mvp_stats_line}"

**SECTION 3 (RIGHT) — '{right_sec_title}':**
- Top header line: '{right_sec_title}'
- A curved red 3D ribbon banner header with "{recruitment_title}" in bold white typography
- Vertical bulleted list below in crisp white text:
  - 대상 : {target_audience}
{bullets_prompt_text}
- A red accent vertical glowing bar separating it from center section

**BOTTOM FOOTER (full width):**
- Next meet-up announcement line: "{next_meetup}"
- Yellow highlighted caution box with warning alert icon: "{caution_box}"
- Application and contact info row (split):
  - 순위/선수기록 : {apply_url}
  - 밴드 : {band_url}    — 문의 : {contact_info}

**STYLE REQUIREMENTS (OPTIMIZED FOR NANO BANANA / MIDJOURNEY / FLUX):**
- Aspect Ratio: 4:3 (--ar 4:3)
- Style: Professional Korean sports broadcast television motion graphic, ESPN/KBO broadcast quality, octane render, 8K resolution, photorealistic, sharp focus, volumetric stadium lighting, 3D typography, premium midnight navy and gold palette, no blur, high contrast."""

        ai_prompt_ko = f"""[나노바나나 / AI 고품질 이미지 생성 프롬프트 - 2026 시즌 결산 4:3 방송 포스터]

■ 구도 및 비율: 4:3 화면비 (가로 960 × 세로 720 기준), 딥 네이비 배경의 방송용 그래픽
■ 상단 3개 섹션 타이틀: '{left_sec_title}', '{center_sec_title}', '{right_sec_title}'

1. 좌측 섹션 [{left_sec_title}]:
- 상단 헤더: '{left_sec_title}'
- 3D 입체 타이틀: "2026 W.B.C. 시즌 종합 결산" (화이트 & 골드 크림 3D 텍스트)
- 교차된 목재 야구 배트와 중앙 야구공 엠블럼, 상단 스타디움 조명 빛줄기
- 날짜 리본 배지: "{dstr}"
- 승리 부제: "{win_subtitle}"
- 시즌 팀 순위표 (팀명, 승, 패, 무, 득점, 안타, 홈런, 팀타율)
  - {lead_team['name']}: {lead_stats_str}
  - {trail_team['name']}: {trail_stats_str}

2. 중앙 섹션 [{center_sec_title}]:
- 상단 헤더: '{center_sec_title}'
- 3단 시상대(포디움)와 금/은/동 메달 (1위 {p1_name}, 2위 {p2_name}, 3위 {p3_name})
- 시즌 누적 타율 TOP 6 캡슐 바 리스트 (각 행마다 이름 옆에 타율 기록을 좌측정렬로 일치된 열에 배치, MVP 선수 행 우측에 황금 실링 배지 부착):
{ranks_prompt_text}
- 하단 👑 시즌 종합 MVP 배지 및 기록 박스: "시즌 종합 MVP : {mvp_name} ({mvp_info['team']})"

3. 우측 섹션 [{right_sec_title}]:
- 상단 헤더: '{right_sec_title}'
- 입체 곡선 레드 3D 리본 타이틀: "{recruitment_title}"
- 모집 세부 안내 항목:
  - 대상 : {target_audience}
{bullets_prompt_text}

4. 하단 전체 푸터:
- 정기모임 일정: "{next_meetup}"
- 옐로우 강조 주의 박스: "{caution_box}"
- 하단 정보: 순위/선수기록 {apply_url} | 밴드 {band_url} | 문의 {contact_info}

■ 스타일 키워드: 8K 해상도, KBO 스포츠 방송 그래픽, 스타디움 스포트라이트, 4:3 종횡비, 네이비 & 골드 럭셔리 질감"""

        medals = ['🥇','🥈','🥉','  4','  5', '  6']
        top6_msg = ''
        for i, r in enumerate(top6):
            m = medals[i] if i < 3 else f'  {i+1}'
            disp_name = r.get('display_name') or r['name']
            top6_msg += f"\n   {m} {disp_name} ({r['team']}) - {r['mvp_pts']}점 ({r['ab']}타수 {r['hits']}안타 {r['rbi']}타점, {r['hr']}홈런, 타율 {r['avg']})"

        long_msg = f"""🏆 2026 W.B.C 시즌 종합 결산 리포트 🏆

🌍 세계로교회 World Believers Club
📅 {dstr}

━━━━━━━━━━━━━━━━━━━━━
⚡ 팀 누적 전적
━━━━━━━━━━━━━━━━━━━━━

🔥 Believers Team: {b_wins}승 {ties}무 {w_wins}패 (총 {b_runs}득점, {b_th}안타, {b_thr}홈런, 팀타율 {b_avg})
⚡ World Team:     {w_wins}승 {ties}무 {b_wins}패 (총 {w_runs}득점, {w_th}안타, {w_thr}홈런, 팀타율 {w_avg})

▶ {win_subtitle}

━━━━━━━━━━━━━━━━━━━━━
🎊 2026 시즌 영예의 시상 (Season Awards)
━━━━━━━━━━━━━━━━━━━━━

👑 시즌 종합 MVP: {mvp_honor} ({mvp_info['team']})
   [🔥 종합 {mvp_info['mvp_pts']}점 | {mvp_info['ab']}타수 {mvp_info['hits']}안타 {mvp_info['rbi']}타점 {mvp_info['hr']}홈런, 타율 {mvp_info['avg']}]

📈 시즌 타자 순위 TOP 6 (종합 활약도순){top6_msg}

━━━━━━━━━━━━━━━━━━━━━
📢 {recruitment_title}
- 대상: {target_audience}
{bullets_msg_text}

{next_meetup}
{caution_box}

⚾ 순위/선수기록: {apply_url}
📱 밴드: {band_url} (문의: {contact_info})

믿음으로 스윙하라, 세계로 나아가라! ⚾🙏
#세계로교회 #WBC #시즌결산 #스크린야구"""

        lead_player = top6[0] if top6 else None
        lead_player_str = f"{lead_player.get('display_name', lead_player['name'])} [{lead_player['mvp_pts']}점] (타율 {lead_player['avg']})" if lead_player else "—"

        short_msg = f"""🏆 2026 W.B.C 시즌 종합 결산 | {dstr}

🔥 Believers ({b_wins}승 {w_wins}패 / {b_runs}득점)
⚡ World     ({w_wins}승 {b_wins}패 / {w_runs}득점)

👑 시즌 종합 MVP: {mvp_honor} ({mvp_info['team']})
🎯 시즌 최고 타자(1위): {lead_player_str}

📢 {recruitment_title} : {target_audience}
⚾ 순위/선수기록 : {apply_url}

믿음으로 스윙하라! ⚾🙏"""

        graphic_data = {
            'data_mode': 'season',
            'game_title': '2026 W.B.C. 시즌 종합 결산',
            'game_number': '시즌종합',
            'game_date': dstr,
            'winner_name': lead_team['name'],
            'loser_name': trail_team['name'],
            'winner_score': lead_team['runs'],
            'loser_score': trail_team['runs'],
            'win_subtitle': win_subtitle,
            'table_type': 'season',
            'table_headers': ['TEAM', '경기', '승', '패', '무', '득점', '안타', 'HR', '팀타율'],
            'winner_scores': [f"{total_games_count}G", f"{lead_team['wins']}W", f"{lead_team['losses']}L", f"{lead_team['ties']}D", f"{lead_team['runs']}", f"{lead_team['hits']}", f"{lead_team['hr']}", f"{lead_team['avg']}"],
            'loser_scores': [f"{total_games_count}G", f"{trail_team['wins']}W", f"{trail_team['losses']}L", f"{trail_team['ties']}D", f"{trail_team['runs']}", f"{trail_team['hits']}", f"{trail_team['hr']}", f"{trail_team['avg']}"],
            'winner_h': lead_team['hits'],
            'winner_hr': lead_team['hr'],
            'winner_e': 0,
            'loser_h': trail_team['hits'],
            'loser_hr': trail_team['hr'],
            'loser_e': 0,
            'top_ranks': top6,
            'ranking_table': ranking_table,
            'left_sec_title': left_sec_title,
            'center_sec_title': center_sec_title,
            'right_sec_title': right_sec_title,
            'mvp': mvp_info,
            'promo': {
                'recruitment_title': recruitment_title,
                'target_audience': target_audience,
                'bullets': bullets,
                'next_meetup': next_meetup,
                'caution_box': caution_box,
                'apply_url': apply_url,
                'band_url': band_url,
                'contact_info': contact_info
            }
        }

        return {
            'long': long_msg,
            'short': short_msg,
            'ai_prompt': ai_prompt,
            'ai_prompt_ko': ai_prompt_ko,
            'graphic_data': graphic_data
        }

    # ─────────────────────────────────────────────
    # [모드 B] 회차별 단일 경기 모드 (기본)
    # ─────────────────────────────────────────────
    if not gid:
        game = conn.execute('SELECT * FROM games ORDER BY game_date DESC, id DESC LIMIT 1').fetchone()
        if game:
            gid = game['id']
    else:
        game = conn.execute('SELECT * FROM games WHERE id=?', (gid,)).fetchone()

    if not game:
        conn.close()
        return jsonify({'err':'경기를 찾을 수 없습니다.'}), 404

    recs = conn.execute('''
        SELECT p.name,p.title,br.team,br.ab,br.hits,br.singles,br.doubles,
               br.triples,br.hr,br.rbi,br.avg,br.slg,br.k,br.dp
        FROM batting_records br JOIN players p ON p.id=br.player_id
        WHERE br.game_id=? ORDER BY br.avg DESC,br.hits DESC
    ''',(gid,)).fetchall()
    conn.close()

    gnum     = game['game_number'] or '?'
    dstr     = fmt_date(game['game_date'])
    ws_score = game['world_score'] if game['world_score'] is not None else '?'
    bs_score = game['believers_score'] if game['believers_score'] is not None else '?'

    rec_list = []
    for r in recs:
        rd = dict(r)
        rd['mvp_pts'] = calc_mvp_points(r)
        rec_list.append(rd)

    distinct_teams = sorted(list(set(r['team'] for r in rec_list)))
    def ts(rs):
        ab=sum(r['ab'] for r in rs); h=sum(r['hits'] for r in rs)
        hr=sum(r['hr'] for r in rs)
        rbi=sum(r['rbi'] for r in rs)
        return ab,h,hr,rbi,(round(h/ab,3) if ab>0 else 0)

    team_stats_blocks = []
    for tname in distinct_teams:
        trs = [r for r in rec_list if r['team']==tname]
        tab, th, thr, trbi, tavg = ts(trs)
        team_stats_blocks.append(f"▶ {tname}\n  타수 {tab} | 안타 {th} | 타율 {tavg:.3f} | 홈런 {thr} | 타점 {trbi}")

    team_stats_str = "\n\n".join(team_stats_blocks)

    # MVP 추천용 종합점수 순 정렬
    sorted_mvp_hitters = sorted([r for r in rec_list if r['ab'] > 0], key=lambda x: x['mvp_pts'], reverse=True)

    # 순위표용 타율 기준 순위 정렬 (동률시 안타수 > 타수 > 타점 > 홈런 > MVP점수 순)
    sorted_hitters = sorted(
        [r for r in rec_list if r['ab'] > 0],
        key=lambda x: (x.get('avg', 0.0), x.get('hits', 0), x.get('ab', 0), x.get('rbi', 0), x.get('hr', 0), x.get('mvp_pts', 0.0)),
        reverse=True
    ) + [r for r in rec_list if r.get('ab', 0) <= 0]

    hr_lead = sorted([r for r in rec_list if r['hr'] > 0], key=lambda x: -x['hr'])
    rbi_lead = sorted([r for r in rec_list if r['rbi'] > 0], key=lambda x: -x['rbi'])

    # MVP 및 특별 시상자 산정
    awards = calc_game_awards(gid)
    mip_input    = d.get('mip', '').strip()
    unsung_input = d.get('unsung', '').strip()
    hustle_input = d.get('hustle', '').strip()

    def get_row(name):
        for r in rec_list:
            if r['name'] == name: return r
        return None

    # MVP
    mvp_row = None
    if mvp: mvp_row = get_row(mvp)
    if not mvp_row and sorted_mvp_hitters: mvp_row = sorted_mvp_hitters[0]

    mvp_detail = ""
    if mvp_row:
        mvp_name = mvp_row['name']
        mvp_pts = mvp_row.get('mvp_pts', calc_mvp_points(mvp_row))
        mvp_detail = f" [🔥 종합 {mvp_pts}점 | {mvp_row['ab']}타수 {mvp_row['hits']}안타 {mvp_row['rbi']}타점"
        if mvp_row['hr'] > 0: mvp_detail += f" {mvp_row['hr']}홈런"
        mvp_detail += f", 타율 {mvp_row['avg']:.3f}]"
    else:
        mvp_name = mvp or '—'

    # MIP
    mip_row = get_row(mip_input) if mip_input else awards.get('mip')
    mip_name = mip_row['name'] if mip_row else ''
    mip_detail = ""
    if mip_row:
        if awards.get('mip') and mip_name == awards['mip']['name'] and awards.get('mip_reason'):
            mip_detail = f" {awards['mip_reason']}"
        else:
            mip_detail = f" {mip_row['ab']}타수 {mip_row['hits']}안타 (타율 {mip_row['avg']:.3f}) 눈부신 기량 발전!"

    # Unsung Hero
    unsung_row = get_row(unsung_input) if unsung_input else awards.get('unsung')
    unsung_name = unsung_row['name'] if unsung_row else ''
    unsung_detail = ""
    if unsung_row:
        if awards.get('unsung') and unsung_name == awards['unsung']['name'] and awards.get('unsung_reason'):
            unsung_detail = f" {awards['unsung_reason']}"
        else:
            unsung_detail = f" {unsung_row['batting_order']}번 타순 {unsung_row['ab']}타수 {unsung_row['hits']}안타 {unsung_row['rbi']}타점 팀 헌신!"

    # Hustle Player
    hustle_row = get_row(hustle_input) if hustle_input else awards.get('hustle')
    hustle_name = hustle_row['name'] if hustle_row else ''
    hustle_detail = ""
    if hustle_row:
        if awards.get('hustle') and hustle_name == awards['hustle']['name'] and awards.get('hustle_reason'):
            hustle_detail = f" {awards['hustle_reason']}"
        else:
            hustle_detail = f" 삼진 {hustle_row['k']}개 {hustle_row['ab']}타수 전력 배팅과 투혼!"

    mvp_title = mvp_row.get('title', '') if mvp_row else (awards.get('mvp', {}).get('title', '') if awards.get('mvp') else '')
    mvp_honor = format_player_honorific(mvp_name, mvp_title)

    mip_title = mip_row.get('title', '') if mip_row else (awards.get('mip', {}).get('title', '') if awards.get('mip') else '')
    mip_honor = format_player_honorific(mip_name, mip_title)

    unsung_title = unsung_row.get('title', '') if unsung_row else (awards.get('unsung', {}).get('title', '') if awards.get('unsung') else '')
    unsung_honor = format_player_honorific(unsung_name, unsung_title)

    hustle_title = hustle_row.get('title', '') if hustle_row else (awards.get('hustle', {}).get('title', '') if awards.get('hustle') else '')
    hustle_honor = format_player_honorific(hustle_name, hustle_title)

    special_awards_lines = []
    if mip_name and mip_name != mvp_name:
        special_awards_lines.append(f"✨ MIP (기량 발전상): {mip_honor} [{mip_detail.strip()}]")
    if unsung_name and unsung_name != mvp_name and unsung_name != mip_name:
        special_awards_lines.append(f"🛡️ 언성 히어로 (숨은 공로상): {unsung_honor} [{unsung_detail.strip()}]")
    if hustle_name and hustle_name != mvp_name and hustle_name != mip_name and hustle_name != unsung_name:
        special_awards_lines.append(f"🔥 허슬 플레이어 (열정 투혼상): {hustle_honor} [{hustle_detail.strip()}]")

    special_awards_str = ("\n" + "\n".join(special_awards_lines)) if special_awards_lines else ""

    hr_line = ''
    if hr_lead:
        hr_line = '\n💣 홈런: ' + '  '.join([f"{format_player_display(r['name'], r.get('title'))} {r['hr']}방🚀" for r in hr_lead])

    rbi_line = ""
    if rbi_lead:
        rbi_line = "\n🎯 타점왕(해결사): " + "  ".join([f"{format_player_display(r['name'], r.get('title'))} {r['rbi']}타점" for r in rbi_lead[:3]])

    medals = ['🥇','🥈','🥉','  4','  5']
    top5 = ''
    for i, r in enumerate(sorted_hitters[:5]):
        m = medals[i] if i < 3 else f'  {i+1}'
        disp_name = format_player_display(r['name'], r.get('title'))
        top5 += f"\n   {m} {disp_name}  {r['mvp_pts']}점 ({r['ab']}타수 {r['hits']}안타 {r['rbi']}타점"
        if r['hr'] > 0: top5 += f" {r['hr']}홈런"
        top5 += f" 타율 {r['avg']:.3f})"

    long_msg = f"""⚾ W.B.C {gnum}번째 경기 결과! ⚾

🌍 세계로교회 World Believers Club
📅 {dstr}

━━━━━━━━━━━━━━━━━━━━━
🏆 경기 결과
━━━━━━━━━━━━━━━━━━━━━

⚡ World Team       {ws_score}점
🔥 Believers Team   {bs_score}점

━━━━━━━━━━━━━━━━━━━━━
📊 팀 타격 기록
━━━━━━━━━━━━━━━━━━━━━

{team_stats_str}

━━━━━━━━━━━━━━━━━━━━━
🎊 오늘의 영예의 시상 (Awards)
━━━━━━━━━━━━━━━━━━━━━

🏅 MVP: {mvp_honor}{mvp_detail}{special_awards_str}{rbi_line}{hr_line}

📈 활약 타자 TOP 5 (가중치 종합점수순){top5}

━━━━━━━━━━━━━━━━━━━━━
📢 {recruitment_title}
- 대상: {target_audience}
{bullets_msg_text}

{next_meetup}
{caution_box}

⚾ 순위/선수기록: {apply_url}
📱 밴드: {band_url} (문의: {contact_info})

믿음으로 스윙하라, 세계로 나아가라! ⚾🙏

#세계로교회 #WBC #WorldBelieversClub
#스크린야구 #전도회 #야빠"""

    short_mip_str = f"\n✨ MIP (기량발전): {mip_honor}" if mip_name else ""
    short_unsung_str = f"\n🛡️ 언성 히어로: {unsung_honor}" if unsung_name else ""

    lead_hitter_info = "—"
    if sorted_hitters:
        lh = sorted_hitters[0]
        lh_disp = format_player_display(lh['name'], lh.get('title'))
        lead_hitter_info = f"{lh_disp} [🔥 {lh['mvp_pts']}점] ({lh['ab']}타수 {lh['hits']}안타 {lh['rbi']}타점 타율 {lh['avg']:.3f})"

    short_msg = f"""⚾ W.B.C 경기 결과 | {dstr}

⚡ World Team  {ws_score}점
🔥 Believers  {bs_score}점

🏅 MVP: {mvp_honor}{mvp_detail}{short_mip_str}{short_unsung_str}
🎯 경기 최고 활약(종합 1위): {lead_hitter_info}
{rbi_line}{hr_line}

📢 {recruitment_title} : {target_audience}
⚾ 순위/선수기록 : {apply_url}

오늘도 감사합니다 🙏 믿음으로 스윙하라! ⚾
#세계로교회 #WBC #스크린야구 #야빠"""

    # 스코어보드 데이터
    sb = get_scoreboard_data(game)
    sb_teams = sb.get('teams', []) if sb else []
    winner_team_obj = None
    loser_team_obj = None
    if len(sb_teams) >= 2:
        if sb_teams[0].get('is_winner'):
            winner_team_obj = sb_teams[0]
            loser_team_obj = sb_teams[1]
        elif sb_teams[1].get('is_winner'):
            winner_team_obj = sb_teams[1]
            loser_team_obj = sb_teams[0]
        else:
            winner_team_obj = sb_teams[0]
            loser_team_obj = sb_teams[1]
    elif len(sb_teams) == 1:
        winner_team_obj = sb_teams[0]
        loser_team_obj = sb_teams[0]

    start_inn = sb.get('start_inning', 1) if sb else 1
    played_inns = sb.get('played_innings', sb.get('innings_count', 9) if sb else 9) if sb else 9
    innings_list = list(range(start_inn, start_inn + played_inns))

    def slice_scores(t_obj):
        if not t_obj: return []
        sc = t_obj.get('scores', [])
        start_idx = max(0, start_inn - 1)
        end_idx = start_idx + played_inns
        sliced = sc[start_idx:end_idx]
        while len(sliced) < len(innings_list):
            sliced.append(0)
        return sliced

    winner_scores = slice_scores(winner_team_obj)
    loser_scores = slice_scores(loser_team_obj)
    winner_name = winner_team_obj['name'] if winner_team_obj else 'Believers'
    loser_name = loser_team_obj['name'] if loser_team_obj else 'World'
    winner_score = winner_team_obj.get('r', 0) if winner_team_obj else 0
    loser_score = loser_team_obj.get('r', 0) if loser_team_obj else 0
    winner_h = winner_team_obj.get('h', 0) if winner_team_obj else 0
    loser_h = loser_team_obj.get('h', 0) if loser_team_obj else 0
    winner_hr = winner_team_obj.get('hr', 0) if winner_team_obj else 0
    loser_hr = loser_team_obj.get('hr', 0) if loser_team_obj else 0
    winner_e = winner_team_obj.get('e', 0) if winner_team_obj else 0
    loser_e = loser_team_obj.get('e', 0) if loser_team_obj else 0

    top6 = []
    for i, r in enumerate(sorted_hitters[:6]):
        top6.append({
            'rank': i + 1,
            'name': r['name'],
            'title': r.get('title', ''),
            'team': r['team'],
            'avg': f"{r['avg']:.3f}" if r['ab'] > 0 else ".000",
            'hr': r['hr'],
            'rbi': r['rbi'],
            'hits': r['hits'],
            'ab': r['ab'],
            'mvp_pts': r['mvp_pts'],
            'is_mvp': (r['name'] == mvp_name)
        })

    mvp_stats_line = f"{mvp_row['mvp_pts']}점 / {mvp_row['ab']}타수 {mvp_row['hits']}안타 {mvp_row['rbi']}타점 {mvp_row['hr']}홈런" if mvp_row else "—"
    mvp_info = {
        'name': mvp_name,
        'title': mvp_title,
        'team': mvp_row['team'] if mvp_row else 'W.B.C',
        'mvp_pts': mvp_row.get('mvp_pts', 0) if mvp_row else 0,
        'ab': mvp_row.get('ab', 0) if mvp_row else 0,
        'hits': mvp_row.get('hits', 0) if mvp_row else 0,
        'rbi': mvp_row.get('rbi', 0) if mvp_row else 0,
        'hr': mvp_row.get('hr', 0) if mvp_row else 0,
        'avg': f"{mvp_row['avg']:.3f}" if (mvp_row and mvp_row.get('ab', 0) > 0) else ".000",
        'stats_line': mvp_stats_line
    }

    innings_header_str = " ".join(str(inn) for inn in innings_list)
    winner_inn_str = " ".join(str(s) for s in winner_scores)
    loser_inn_str = " ".join(str(s) for s in loser_scores)

    ranks_prompt_lines = []
    for i, r in enumerate(top6):
        mvp_badge = " [MVP]" if r['is_mvp'] else ""
        stat_summary = format_rank_stat_line(r)
        if i == 0:
            ranks_prompt_lines.append(f"  - 1위 row in gold highlight: {r['name']}   {stat_summary}{mvp_badge}")
        else:
            ranks_prompt_lines.append(f"  - {i+1}위: {r['name']}   {stat_summary}{mvp_badge}")
    ranks_prompt_text = "\n".join(ranks_prompt_lines) if ranks_prompt_lines else "  - 1위: 기록 대기중"

    left_sec_title = "MATCH RESULTS"
    center_sec_title = "TOP RANKINGS & MVP"
    right_sec_title = "JOIN THE CLUB"

    p1_name = top6[0]['name'] if top6 else '—'
    p2_name = top6[1]['name'] if len(top6) > 1 else '—'
    p3_name = top6[2]['name'] if len(top6) > 2 else '—'

    ai_prompt = f"""Create a Korean baseball tournament results announcement graphic in a 4:3 aspect ratio with an ultra-dramatic sports broadcast television aesthetic on a deep navy blue background. The layout must be divided into THREE distinct vertical sections with subtle glowing dividers, labeled '{left_sec_title}', '{center_sec_title}', '{right_sec_title}' at the top, and a full-width bottom footer.

**SECTION 1 (LEFT) — '{left_sec_title}':**
- Top header line: '{left_sec_title}'
- Bold large 3D title: "제{gnum}회 W.B.C. 경기결과" stacked in 3-4 lines with white and gold/cream metallic 3D text
- Crossed wooden baseball bats behind the title with a photorealistic baseball in the center
- Bright stadium floodlights illuminating the scene from upper corners with volumetric light rays
- Date badge/ribbon: "{dstr}"
- Subtitle line: "{winner_name} WIN! {winner_score}:{loser_score} 승리"
- Mini baseball scoreboard at the bottom showing columns: TEAM, {innings_header_str}, R, H, HR, with two team rows (winner on top in highlighted gold color, loser below):
  - {winner_name}: {winner_inn_str} {winner_score} {winner_h} {winner_hr}
  - {loser_name}: {loser_inn_str} {loser_score} {loser_h} {loser_hr}

**SECTION 2 (CENTER) — '{center_sec_title}':**
- Top header line: '{center_sec_title}'
- 3-tier podium graphic at the top with gold/silver/bronze medals (🥇 1위, 🥈 2위, 🥉 3위) displaying top player names: 1위 {p1_name}, 2위 {p2_name}, 3위 {p3_name}
- Vertical rank list with rounded rectangle white capsule rows for each rank (1위 through 6위). Each row displays the rank badge, player name, and their batting stats directly next to the name left-aligned in a clean, consistent vertical column across all rows:
{ranks_prompt_text}
  - A shiny gold circular "MVP" ribbon seal attached to the right side of the MVP row
- MVP summary block at bottom with a crown icon: "경기 MVP : {mvp_name} ({mvp_info['team']})" and stats line "{mvp_stats_line}"

**SECTION 3 (RIGHT) — '{right_sec_title}':**
- Top header line: '{right_sec_title}'
- A curved red 3D ribbon banner header with "{recruitment_title}" in bold white typography
- Vertical bulleted list below in crisp white text:
  - 대상 : {target_audience}
{bullets_prompt_text}
- A red accent vertical glowing bar separating it from center section

**BOTTOM FOOTER (full width):**
- Next meet-up announcement line: "{next_meetup}"
- Yellow highlighted caution box with warning alert icon: "{caution_box}"
- Application and contact info row (split):
  - 순위/선수기록 : {apply_url}
  - 밴드 : {band_url}    — 문의 : {contact_info}

**STYLE REQUIREMENTS (OPTIMIZED FOR NANO BANANA / MIDJOURNEY / FLUX):**
- Aspect Ratio: 4:3 (--ar 4:3)
- Style: Professional Korean sports broadcast television motion graphic, ESPN/KBO broadcast quality, octane render, 8K resolution, photorealistic, sharp focus, volumetric stadium lighting, 3D typography, premium midnight navy and gold palette, no blur, high contrast."""

    ai_prompt_ko = f"""[나노바나나 / AI 고품질 이미지 생성 프롬프트 - 제{gnum}회 경기 결과 4:3 방송 포스터]

■ 구도 및 비율: 4:3 화면비 (가로 960 × 세로 720 기준), 딥 네이비 배경의 방송용 그래픽
■ 상단 3개 섹션 타이틀: '{left_sec_title}', '{center_sec_title}', '{right_sec_title}'

1. 좌측 섹션 [{left_sec_title}]:
- 상단 헤더: '{left_sec_title}'
- 3D 입체 타이틀: "제{gnum}회 W.B.C. 경기결과" (화이트 & 골드 크림 3D 텍스트)
- 교차된 목재 야구 배트와 중앙 야구공 엠블럼, 상단 스타디움 조명 빛줄기
- 날짜 리본 배지: "{dstr}"
- 승리 부제: "{winner_name} WIN! {winner_score}:{loser_score} 승리"
- 하단 미니 LED 전광판 스코어보드 (팀명, {innings_header_str}, R, H, HR):
  - {winner_name}: {winner_inn_str} {winner_score} {winner_h} {winner_hr} (승리팀 골드 하이라이트)
  - {loser_name}: {loser_inn_str} {loser_score} {loser_h} {loser_hr}

2. 중앙 섹션 [{center_sec_title}]:
- 상단 헤더: '{center_sec_title}'
- 3단 시상대(포디움)와 금/은/동 메달 (1위 {p1_name}, 2위 {p2_name}, 3위 {p3_name})
- 1위~6위 흰색 캡슐형 순위 리스트 (각 행마다 이름 옆에 타율 기록을 좌측정렬로 일치된 열에 배치, MVP 선수 행 우측에 황금 실링 배지 부착):
{ranks_prompt_text}
- 하단 👑 경기 MVP 서머리 박스: "경기 MVP : {mvp_name} ({mvp_info['team']})" / "{mvp_stats_line}"

3. 우측 섹션 [{right_sec_title}]:
- 상단 헤더: '{right_sec_title}'
- 입체 곡선 레드 3D 리본 타이틀: "{recruitment_title}"
- 모집 세부 안내 항목:
  - 대상 : {target_audience}
{bullets_prompt_text}

4. 하단 전체 푸터:
- 정기모임 일정: "{next_meetup}"
- 옐로우 강조 주의 박스: "{caution_box}"
- 하단 정보: 순위/선수기록 {apply_url} | 밴드 {band_url} | 문의 {contact_info}

■ 스타일 키워드: 8K 해상도, KBO 스포츠 방송 그래픽, 스타디움 스포트라이트, 4:3 종횡비, 네이비 & 골드 럭셔리 질감"""

    ranking_table = []
    for i, r in enumerate(sorted_hitters):
        special_tag = ""
        if r['name'] == mvp_name: special_tag = "🏅 경기 MVP"
        elif mip_name and r['name'] == mip_name: special_tag = "✨ MIP"
        elif unsung_name and r['name'] == unsung_name: special_tag = "🛡️ 언성"
        elif hustle_name and r['name'] == hustle_name: special_tag = "🔥 허슬"
        ranking_table.append({
            'rank': i + 1,
            'name': r['name'],
            'title': r.get('title', ''),
            'team': r['team'],
            'avg': f"{r['avg']:.3f}" if r['ab'] > 0 else ".000",
            'hr': r['hr'],
            'rbi': r['rbi'],
            'hits': r['hits'],
            'ab': r['ab'],
            'k': r.get('k', 0),
            'mvp_pts': r['mvp_pts'],
            'is_mvp': (r['name'] == mvp_name),
            'special_award': special_tag
        })

    graphic_data = {
        'data_mode': 'single',
        'game_title': f"제{gnum}회 W.B.C. 경기결과",
        'game_number': gnum,
        'game_date': fmt_badge_date(game['game_date']),
        'winner_name': winner_name,
        'loser_name': loser_name,
        'winner_score': winner_score,
        'loser_score': loser_score,
        'win_subtitle': f"{winner_name} WIN! {winner_score}:{loser_score} 승리",
        'table_type': 'game',
        'winner_h': winner_h,
        'winner_hr': winner_hr,
        'winner_e': winner_e,
        'loser_h': loser_h,
        'loser_hr': loser_hr,
        'loser_e': loser_e,
        'innings': innings_list,
        'winner_scores': winner_scores,
        'loser_scores': loser_scores,
        'top_ranks': top6,
        'ranking_table': ranking_table,
        'left_sec_title': left_sec_title,
        'center_sec_title': center_sec_title,
        'right_sec_title': right_sec_title,
        'mvp': mvp_info,
        'promo': {
            'recruitment_title': recruitment_title,
            'target_audience': target_audience,
            'bullets': bullets,
            'next_meetup': next_meetup,
            'caution_box': caution_box,
            'apply_url': apply_url,
            'band_url': band_url,
            'contact_info': contact_info
        }
    }

    return {
        'long': long_msg,
        'short': short_msg,
        'ai_prompt': ai_prompt,
        'ai_prompt_ko': ai_prompt_ko,
        'graphic_data': graphic_data,
        'mvp_cands': sorted_mvp_hitters[:5] if data_mode == 'single' else sorted_season_mvp[:5],
        'awards': awards if data_mode == 'single' else {}
    }

@app.route('/manual')
def manual_page():
    return render_template('manual.html')

@app.route('/players')
@admin_required
def players_page():
    conn = get_db()
    pl = conn.execute('''
        SELECT p.*,COUNT(DISTINCT br.game_id) gc
        FROM players p LEFT JOIN batting_records br ON br.player_id=p.id
        GROUP BY p.id ORDER BY p.team,p.id
    ''').fetchall()
    conn.close()
    return render_template('players.html', players=pl)

@app.route('/players/add', methods=['POST'])
@admin_required
def player_add():
    name = request.form.get('name','').strip()
    team = request.form.get('team','W.B.C').strip() or 'W.B.C'
    title = request.form.get('title','').strip()
    if name:
        conn = get_db()
        conn.execute('INSERT INTO players(name,team,title) VALUES(?,?,?)',(name,team,title))
        conn.commit(); conn.close()
        disp = format_player_display(name, title)
        flash(f'✅ {disp} 선수가 등록되었습니다.','success')
    return redirect(url_for('players_page'))

@app.route('/players/<int:pid>/update_title', methods=['POST'])
@admin_required
def player_update_title(pid):
    title = request.form.get('title','').strip()
    conn = get_db()
    conn.execute('UPDATE players SET title=? WHERE id=?', (title, pid))
    conn.commit()
    player = conn.execute('SELECT name FROM players WHERE id=?', (pid,)).fetchone()
    conn.close()
    pname = player['name'] if player else '선수'
    disp = format_player_display(pname, title)
    flash(f'✅ {disp} 직책(직분)이 업데이트되었습니다.', 'success')
    return redirect(url_for('players_page'))

@app.route('/players/<int:pid>/toggle', methods=['POST'])
@admin_required
def player_toggle(pid):
    conn = get_db()
    conn.execute('UPDATE players SET is_active=1-is_active WHERE id=?',(pid,))
    conn.commit(); conn.close()
    return redirect(url_for('players_page'))

@app.route('/api/export/excel/<int:gid>')
def export_excel(gid):
    try: import openpyxl
    except: return '패키지 없음',500
    from openpyxl.styles import Font,PatternFill,Alignment
    conn = get_db()
    game = conn.execute('SELECT * FROM games WHERE id=?',(gid,)).fetchone()
    recs = conn.execute('''
        SELECT p.name,br.team,br.batting_order,
               br.inn1,br.inn2,br.inn3,br.inn4,br.inn5,br.inn6,br.inn7,
               br.inn8,br.inn9,br.inn10,br.inn11,br.inn12,br.inn13,
               br.ab,br.hits,br.singles,br.doubles,br.triples,br.hr,
               br.rbi,br.k,br.out_count,br.dp,br.avg,br.slg,br.obp
        FROM batting_records br JOIN players p ON p.id=br.player_id
        WHERE br.game_id=? ORDER BY br.team,br.batting_order
    ''',(gid,)).fetchall()
    conn.close()
    wb = openpyxl.Workbook(); ws = wb.active
    ws.title = f"{game['game_date']} 기록"
    hdr = ['타순','선수명','팀','1이닝','2이닝','3이닝','4이닝','5이닝',
           '6이닝','7이닝','8이닝','9이닝','10이닝','11이닝','12이닝','13이닝',
           '타수','안타','1루타','2루타','3루타','홈런','타점','삼진','아웃','병살','타율','장타율','출루율']
    hfill = PatternFill("solid",fgColor="1F4E79")
    hfont = Font(bold=True,color="FFFFFF")
    for ci,h in enumerate(hdr,1):
        c=ws.cell(1,ci,h); c.fill=hfill; c.font=hfont
        c.alignment=Alignment(horizontal='center')
    for ri,r in enumerate(recs,2):
        for ci,v in enumerate([r['batting_order'],r['name'],r['team'],
            r['inn1'],r['inn2'],r['inn3'],r['inn4'],r['inn5'],r['inn6'],r['inn7'],
            r['inn8'],r['inn9'],r['inn10'],r['inn11'],r['inn12'],r['inn13'],
            r['ab'],r['hits'],r['singles'],r['doubles'],r['triples'],r['hr'],
            r['rbi'],r['k'],r['out_count'],r['dp'],r['avg'],r['slg'],r['obp']],1):
            ws.cell(ri,ci,v)
    buf = io.BytesIO(); wb.save(buf); buf.seek(0)
    return send_file(buf,
        download_name=f"WBC_{game['game_date']}_경기기록.xlsx",
        as_attachment=True,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@app.route('/api/players')
def api_players():
    conn = get_db()
    pl = conn.execute(
        'SELECT * FROM players WHERE is_active=1 ORDER BY team,id'
    ).fetchall()
    conn.close()
    return jsonify([dict(p) for p in pl])

@app.route('/analytics')
def analytics_page():
    pid = request.args.get('player_id', type=int)
    conn = get_db()
    players = conn.execute('SELECT id, name, team, title FROM players WHERE is_active=1 ORDER BY team, name').fetchall()
    sel_player = None
    if pid:
        sel_player = conn.execute('SELECT * FROM players WHERE id=?', (pid,)).fetchone()
    if not sel_player and players:
        top_p = conn.execute('''
            SELECT p.*, COUNT(br.id) gc 
            FROM players p JOIN batting_records br ON br.player_id=p.id
            GROUP BY p.id ORDER BY gc DESC, p.id ASC LIMIT 1
        ''').fetchone()
        sel_player = top_p if top_p else players[0]

    badges_map = get_all_player_badges(conn)
    sel_dict = dict(sel_player) if sel_player else None
    if sel_dict:
        badges = badges_map.get(sel_dict['id'], {})
        sel_dict['condition_badge'] = badges.get('condition')
        sel_dict['growth_badge'] = badges.get('growth')

    conn.close()
    return render_template('analytics.html', players=players, sel_player=sel_dict, badges_map=badges_map)

@app.route('/api/analytics/player/<int:pid>')
def api_analytics_player(pid):
    conn = get_db()
    player = conn.execute('SELECT * FROM players WHERE id=?', (pid,)).fetchone()
    if not player:
        conn.close()
        return jsonify({'err': '선수 없음'}), 404

    recs = conn.execute('''
        SELECT g.id as game_id, g.game_date, g.game_number,
               br.ab, br.hits, br.singles, br.doubles, br.triples, br.hr,
               br.rbi, br.k, br.dp, br.avg, br.slg, br.team
        FROM batting_records br
        JOIN games g ON g.id = br.game_id
        WHERE br.player_id = ?
        ORDER BY g.game_date ASC, g.id ASC
    ''', (pid,)).fetchall()
    conn.close()

    timeline = []
    run_ab = 0
    run_hits = 0
    run_hr = 0
    run_rbi = 0
    run_pts = 0.0

    for r in recs:
        game_ab = r['ab'] or 0
        game_hits = r['hits'] or 0
        game_hr = r['hr'] or 0
        game_rbi = r['rbi'] or 0
        game_avg = r['avg'] or 0.0
        game_pts = calc_mvp_points(r)

        run_ab += game_ab
        run_hits += game_hits
        run_hr += game_hr
        run_rbi += game_rbi
        run_pts += game_pts

        c_avg = round(run_hits / run_ab, 3) if run_ab > 0 else 0.0

        label = f"{r['game_number']}회차 ({fmt_date(r['game_date'])})"
        timeline.append({
            'game_id': r['game_id'],
            'game_number': r['game_number'],
            'game_date': r['game_date'],
            'label': label,
            'team': r['team'],
            'ab': game_ab,
            'hits': game_hits,
            'singles': r['singles'] or 0,
            'doubles': r['doubles'] or 0,
            'triples': r['triples'] or 0,
            'hr': game_hr,
            'rbi': game_rbi,
            'k': r['k'] or 0,
            'dp': r['dp'] or 0,
            'game_avg': game_avg,
            'cum_avg': c_avg,
            'game_pts': game_pts,
            'cum_pts': round(run_pts, 1)
        })

    total_games = len(recs)
    overall_avg = round(run_hits / run_ab, 3) if run_ab > 0 else 0.0
    rbi_per_game = round(run_rbi / total_games, 2) if total_games > 0 else 0.0
    hr_per_game = round(run_hr / total_games, 2) if total_games > 0 else 0.0
    avg_pts = round(run_pts / total_games, 1) if total_games > 0 else 0.0

    # 5대 핵심 지표 산출 (100점 만점 정규화)
    contact_score = min(100, max(20, round(overall_avg * 120 + 20)))
    total_slg = round(sum(r['slg'] or 0 for r in recs) / total_games, 3) if total_games > 0 else 0.0
    power_score = min(100, max(20, round(total_slg * 50 + (hr_per_game * 25))))
    clutch_score = min(100, max(20, round(25 + rbi_per_game * 18)))
    total_k = sum(r['k'] or 0 for r in recs)
    k_rate = (total_k / run_ab) if run_ab > 0 else 0.0
    discipline_score = min(100, max(30, round(95 - k_rate * 80)))
    impact_score = min(100, max(20, round(25 + avg_pts * 3.2)))

    radar = {
        'contact': contact_score,
        'power': power_score,
        'clutch': clutch_score,
        'discipline': discipline_score,
        'impact': impact_score
    }

    best_game = max(timeline, key=lambda x: x['game_pts']) if timeline else None

    trend = '유지'
    if len(timeline) >= 2:
        last_g = timeline[-1]
        prev_g = timeline[-2]
        if last_g['cum_avg'] > prev_g['cum_avg'] + 0.01:
            trend = '상승세 🔥'
        elif last_g['cum_avg'] < prev_g['cum_avg'] - 0.01:
            trend = '조정기 💤'
    elif len(timeline) == 1:
        trend = '첫 경기 순항 🚀'

    conn = get_db()
    badges_map = get_all_player_badges(conn)
    conn.close()
    badges = badges_map.get(pid, {})

    p_dict = dict(player)
    p_dict['condition_badge'] = badges.get('condition')
    p_dict['growth_badge'] = badges.get('growth')

    return jsonify({
        'player': p_dict,
        'condition_badge': badges.get('condition'),
        'growth_badge': badges.get('growth'),
        'total_games': total_games,
        'total_ab': run_ab,
        'total_hits': run_hits,
        'total_hr': run_hr,
        'total_rbi': run_rbi,
        'overall_avg': overall_avg,
        'avg_pts': avg_pts,
        'radar': radar,
        'trend': trend,
        'best_game': best_game,
        'timeline': timeline
    })

@app.route('/api/analytics/teams')
def api_analytics_teams():
    conn = get_db()
    games = conn.execute('SELECT id, game_date, game_number, world_score, believers_score FROM games ORDER BY game_date ASC, id ASC').fetchall()
    conn.close()
    return jsonify({'games': [dict(g) for g in games]})

def get_player_report_data(pid):
    conn = get_db()
    player = conn.execute('SELECT * FROM players WHERE id=?', (pid,)).fetchone()
    if not player:
        conn.close()
        return None

    recs = conn.execute('''
        SELECT g.id as game_id, g.game_date, g.game_number,
               br.ab, br.hits, br.singles, br.doubles, br.triples, br.hr,
               br.rbi, br.k, br.dp, br.avg, br.slg, br.obp, br.team
        FROM batting_records br
        JOIN games g ON g.id = br.game_id
        WHERE br.player_id = ?
        ORDER BY g.game_date ASC, g.id ASC
    ''', (pid,)).fetchall()

    timeline = []
    run_ab = 0; run_hits = 0; run_hr = 0; run_rbi = 0; run_pts = 0.0
    run_singles = 0; run_doubles = 0; run_triples = 0; run_k = 0; run_dp = 0

    for r in recs:
        game_ab = r['ab'] or 0
        game_hits = r['hits'] or 0
        game_hr = r['hr'] or 0
        game_rbi = r['rbi'] or 0
        game_avg = r['avg'] or 0.0
        game_pts = calc_mvp_points(r)

        run_ab += game_ab
        run_hits += game_hits
        run_hr += game_hr
        run_rbi += game_rbi
        run_pts += game_pts
        run_singles += (r['singles'] or 0)
        run_doubles += (r['doubles'] or 0)
        run_triples += (r['triples'] or 0)
        run_k += (r['k'] or 0)
        run_dp += (r['dp'] or 0)

        c_avg = round(run_hits / run_ab, 3) if run_ab > 0 else 0.0

        timeline.append({
            'game_id': r['game_id'],
            'game_number': r['game_number'],
            'game_date': r['game_date'],
            'label': f"{r['game_number']}회",
            'ab': game_ab,
            'hits': game_hits,
            'singles': r['singles'] or 0,
            'doubles': r['doubles'] or 0,
            'triples': r['triples'] or 0,
            'hr': game_hr,
            'rbi': game_rbi,
            'k': r['k'] or 0,
            'dp': r['dp'] or 0,
            'game_avg': game_avg,
            'cum_avg': c_avg,
            'game_pts': game_pts
        })

    total_games = len(recs)
    overall_avg = round(run_hits / run_ab, 3) if run_ab > 0 else 0.0
    overall_slg = round((run_singles + run_doubles*2 + run_triples*3 + run_hr*4) / run_ab, 3) if run_ab > 0 else 0.0
    overall_obp = overall_avg
    overall_ops = round(overall_obp + overall_slg, 3)
    rbi_per_game = round(run_rbi / total_games, 2) if total_games > 0 else 0.0
    hr_per_game = round(run_hr / total_games, 2) if total_games > 0 else 0.0
    avg_pts = round(run_pts / total_games, 1) if total_games > 0 else 0.0

    # 5대 능력치 레이더
    contact_score = min(100, max(20, round(overall_avg * 120 + 20)))
    power_score = min(100, max(20, round(overall_slg * 50 + (hr_per_game * 25))))
    clutch_score = min(100, max(20, round(25 + rbi_per_game * 18)))
    k_rate = (run_k / run_ab) if run_ab > 0 else 0.0
    discipline_score = min(100, max(30, round(95 - k_rate * 80)))
    impact_score = min(100, max(20, round(25 + avg_pts * 3.2)))

    radar = {
        'contact': contact_score,
        'power': power_score,
        'clutch': clutch_score,
        'discipline': discipline_score,
        'impact': impact_score
    }

    # 타자 스타일 타이틀
    if overall_avg >= 0.6 and run_hr >= 2:
        style_title = "전천후 슈퍼 슬러거 (Super Slugger)"
    elif run_hr >= 1 or overall_slg >= 0.8:
        style_title = "클러치 파워 히터 (Power Hitter)"
    elif overall_avg >= 0.5:
        style_title = "정밀 타격 마스터 (Precision Contact)"
    elif run_rbi >= 2:
        style_title = "찬스 해결사 (Clutch Specialist)"
    elif discipline_score >= 90:
        style_title = "안정적인 출루형 타자 (On-Base Machine)"
    else:
        style_title = "성장형 올라운드 플레이어 (Rising All-Rounder)"

    # 시상 횟수 집계
    all_game_ids = [g[0] for g in conn.execute('SELECT id FROM games').fetchall()]
    mvp_count = 0
    mip_count = 0
    unsung_count = 0
    for gid in all_game_ids:
        aw = calc_game_awards(gid)
        if aw.get('mvp') and aw['mvp']['player_id'] == pid:
            mvp_count += 1
        if aw.get('mip') and aw['mip']['player_id'] == pid:
            mip_count += 1
        if aw.get('unsung') and aw['unsung']['player_id'] == pid:
            unsung_count += 1

    best_game = max(timeline, key=lambda x: x['game_pts']) if timeline else None

    conn.close()

    # 선수 맞춤형 장단점 및 개선방향 정밀 진단
    scouting = generate_player_scouting_report({
        'player': dict(player),
        'overall_avg': overall_avg,
        'overall_slg': overall_slg,
        'total_ab': run_ab,
        'total_hits': run_hits,
        'total_hr': run_hr,
        'total_rbi': run_rbi,
        'total_k': run_k,
        'total_dp': run_dp,
        'total_games': total_games,
        'radar': radar,
        'style_title': style_title
    })

    return {
        'player': dict(player),
        'total_games': total_games,
        'total_ab': run_ab,
        'total_hits': run_hits,
        'singles': run_singles,
        'doubles': run_doubles,
        'triples': run_triples,
        'total_hr': run_hr,
        'total_rbi': run_rbi,
        'total_k': run_k,
        'total_dp': run_dp,
        'overall_avg': overall_avg,
        'overall_slg': overall_slg,
        'overall_obp': overall_obp,
        'overall_ops': overall_ops,
        'avg_pts': avg_pts,
        'radar': radar,
        'style_title': style_title,
        'mvp_count': mvp_count,
        'mip_count': mip_count,
        'unsung_count': unsung_count,
        'best_game': best_game,
        'timeline': timeline,
        'scouting': scouting
    }

def generate_player_scouting_report(d):
    name = d['player']['name']
    avg = d['overall_avg']
    slg = d['overall_slg']
    ab = d['total_ab']
    hits = d['total_hits']
    hr = d['total_hr']
    rbi = d['total_rbi']
    k = d['total_k']
    dp = d['total_dp']
    games = d['total_games']
    
    k_rate = (k / ab) if ab > 0 else 0.0
    rbi_per_game = (rbi / games) if games > 0 else 0.0
    
    strengths = []
    weaknesses = []
    action_plans = []
    
    # 1. 핵심 강점 (Strengths)
    if hr >= 2 or (hr >= 1 and slg >= 0.8):
        strengths.append({
            'badge': '장타력 폭발',
            'title': '담장을 넘기는 리그 정상급 파워 스윙',
            'desc': f'누적 {hr}홈런, 장타율 {slg:.3f}의 파괴력으로 일발 장타를 생산하는 하체 회전력과 배트 스피드가 압도적입니다.'
        })
    elif hr == 1:
        strengths.append({
            'badge': '장타 잠재력',
            'title': '언제든 담장을 위협하는 펀치력 보유',
            'desc': f'결정적인 한 방(1홈런)을 쳐낼 수 있는 파워 포텐셜을 갖추어 상대 투수에게 큰 위압감을 선사합니다.'
        })

    if avg >= 0.6:
        strengths.append({
            'badge': '정밀 컨택',
            'title': '어떤 코스도 안타로 만드는 정교한 배트 컨트롤',
            'desc': f'시즌 타율 {avg:.3f}의 경이로운 컨택 능력으로 투수의 공을 결대로 받아치는 스프레이 히팅이 일품입니다.'
        })
    elif avg >= 0.4:
        strengths.append({
            'badge': '안정적 컨택',
            'title': '높은 집중력과 견고한 타격 밸런스',
            'desc': f'타율 {avg:.3f}로 타석마다 흔들림 없는 밸런스를 유지하며 양질의 정타를 꾸준히 생산하고 있습니다.'
        })
    
    if rbi >= 3 or rbi_per_game >= 2.0:
        strengths.append({
            'badge': '찬스 해결사',
            'title': '주자를 모두 불러들이는 클러치 히팅',
            'desc': f'총 {rbi}타점(경기당 {rbi_per_game:.1f}점)을 기록하며 득점권 찬스에서 승부를 결정짓는 집중력이 탁월합니다.'
        })
    elif rbi >= 1:
        strengths.append({
            'badge': '타점 생산력',
            'title': '팀 배팅과 득점 기회에서의 해결 의지',
            'desc': f'주자 출루 시 적극적인 배팅으로 귀중한 {rbi}타점을 수확하며 팀 득점의 윤활유 역할을 완벽히 수행합니다.'
        })
        
    if k == 0 and ab >= 3:
        strengths.append({
            'badge': '무삼진/컨택',
            'title': '단 1개의 삼진도 허용하지 않은 완벽한 인플레이 집중력',
            'desc': f'{ab}타석 무삼진으로 스트라이크 카운트 압박 속에서도 반드시 인플레이 타구를 만들어내는 끈질김을 보유했습니다.'
        })
    elif k_rate <= 0.15 and ab >= 4:
        strengths.append({
            'badge': '컨택 집중력',
            'title': '헛스윙을 최소화하는 안정적인 배트 컨트롤',
            'desc': f'낮은 삼진율({k_rate*100:.1f}%)로 매 구질이 스트라이크로 카운트되는 환경에서도 흔들림 없이 정타를 만들어냅니다.'
        })

    if dp == 0 and ab >= 3:
        strengths.append({
            'badge': '작전 수행',
            'title': '병살타 0개의 팀 공격 흐름 유지',
            'desc': '주자 출루 상황에서도 병살타 없이 안정적인 타격을 선보여 공격 흐름을 원활하게 이어갑니다.'
        })

    if len(strengths) == 0:
        strengths.append({
            'badge': '적극성',
            'title': '자신감 있는 스윙과 과감한 타석 어프로치',
            'desc': '타석에서 주저함 없이 본인의 스윙 궤적을 과감하게 가져가며 강한 타구를 생산할 잠재력이 충분합니다.'
        })

    # 2. 보완점 및 주의사항 (Weaknesses & Focus)
    if k >= 3 or k_rate >= 0.35:
        weaknesses.append({
            'badge': '삼진 억제',
            'title': '2스트라이크 이후 결정구 헛스윙 및 타이밍 관리',
            'desc': f'삼진율({k_rate*100:.1f}%) 관리를 위해 카운트가 몰리기 전 초구·2구부터 적극적으로 정타 타이밍을 잡는 어프로치가 권장됩니다.'
        })
    elif k >= 1:
        weaknesses.append({
            'badge': '컨택 보강',
            'title': '결정구 타격 시 히팅 포인트 흔들림 방지',
            'desc': '초구·2구에서는 좋은 타구가 나오나, 2스트라이크 이후 급격한 코스에 배트 중심이 빗나가지 않도록 간결한 스윙이 필요합니다.'
        })

    if hr == 0 and (slg - avg) < 0.1 and hits >= 1:
        weaknesses.append({
            'badge': '장타력 보강',
            'title': '단타 위주의 타구 형성 및 타구 발사각(Launch Angle) 개선',
            'desc': '정타 비율은 우수하나 타구가 주로 내야나 낮게 형성됩니다. 공 밑을 약간 올려치는 어퍼스윙 궤도 보강이 필요합니다.'
        })
        
    if avg < 0.300 and ab >= 3:
        weaknesses.append({
            'badge': '타격 타이밍',
            'title': '패스트볼에 대한 테이크백 시점 및 배트 스타트 속도',
            'desc': '빠른 볼 타이밍에 배트가 살짝 밀려 빗맞는 경우가 있으므로 테이크백을 반 박자 일찍 준비하는 훈련이 권장됩니다.'
        })

    if rbi == 0 and ab >= 3:
        weaknesses.append({
            'badge': '찬스 멘탈',
            'title': '주자 득점권 상황에서의 불필요한 힘 빼기',
            'desc': '주자가 있을 때 장타 의식으로 상체에 힘이 들어갈 수 있으므로, 결대로 가볍게 맞힌다는 여유로운 멘탈이 필요합니다.'
        })

    if dp >= 1:
        weaknesses.append({
            'badge': '땅볼 억제',
            'title': '주자 1루 상황 시 내야 땅볼 타구 억제',
            'desc': f'병살타 {dp}개를 기록한 바 있어 주자가 있을 때는 롤오버 땅볼보다는 공을 외야로 띄우는 어프로치가 중요합니다.'
        })

    if len(weaknesses) == 0:
        weaknesses.append({
            'badge': '타격 일관성',
            'title': '상대 팀의 집중 견제 대비 및 체력 안배',
            'desc': '탁월한 타격감으로 상대 투수진의 집중 표적이 될 수 있으므로, 매 타석 일정한 루틴과 집중력 유지가 핵심입니다.'
        })

    # 3. 개선 방향 및 훈련 솔루션 (Improvement Action Plan)
    if k_rate >= 0.25 or avg < 0.300:
        action_plans.append({
            'focus': '타석 접근법',
            'title': '2스트라이크 투혼: 배트 1인치 짧게 쥐고 컨택 존 형성',
            'desc': '카운트가 불리할 때는 풀스윙 대신 배트를 짧게 쥐고 센터 방면으로 결대로 가볍게 툭 맞히는 컨택 위주 승부 권장.'
        })
    else:
        action_plans.append({
            'focus': '히팅 노림수',
            'title': '초구 및 유리한 카운트에서 자신 있는 코스 전력 배팅',
            'desc': '가장 자신 있는 코스 하나만 미리 노려두고 그 존으로 들어오는 공에는 초구부터 지체 없이 풀스윙으로 공략.'
        })

    if hr == 0 and slg < 0.5:
        action_plans.append({
            'focus': '스윙 궤적',
            'title': '하체 중심 이동 및 10~15도 발사각 어퍼 블로우 연습',
            'desc': '타격 시 앞발을 단단히 고정하고 골반 회전의 반동을 이용해 타구를 외야로 띄워 보내는 장타 메커니즘 훈련 추천.'
        })
    else:
        action_plans.append({
            'focus': '코스 공략',
            'title': '우중간을 가르는 스프레이 히터(Spray Hitter)로의 진화',
            'desc': '당겨치기에 그치지 않고 바깥쪽 코스를 우중간으로 결대로 밀어쳐 장타를 생산하면 상대 수비 시프트를 완벽히 무력화 가능.'
        })

    # 4. 코칭스태프 종합 총평
    if avg >= 0.5 or hr >= 1:
        coach_comment = f"{name} 선수는 팀 타선의 기둥이자 승부처를 직접 지배하는 특급 해결사입니다. 이미 증명된 강력한 스윙 궤적과 타격 자신감을 계속 유지한다면 이번 시즌 팀의 우승과 리그 최고 타자 타이틀을 동시에 거머쥘 것입니다."
    elif avg >= 0.3 or rbi >= 1:
        coach_comment = f"{name} 선수는 팀 배팅과 클러치 상황에서의 센스가 돋보이는 핵심 플레이어입니다. 타격 타이밍과 볼카운트별 접근법을 조금만 더 정교하게 다듬는다면 매 경기 멀티히트와 대량 타점을 쏟아낼 잠재력을 갖추고 있습니다."
    else:
        coach_comment = f"{name} 선수는 타석에서의 뜨거운 승부욕과 무한한 성장 잠재력을 지닌 선수입니다. 첫 경기의 경험을 발판 삼아 몸의 힘을 빼고 센터 방면으로 가볍게 결대로 맞히는 연습을 꾸준히 이어간다면 다음 경기에서 눈부신 반등을 보여줄 것입니다."

    return {
        'strengths': strengths[:3],
        'weaknesses': weaknesses[:2],
        'action_plans': action_plans[:2],
        'coach_comment': coach_comment
    }

@app.route('/report/player/<int:pid>')
def report_player(pid):
    data = get_player_report_data(pid)
    if not data:
        flash('선수를 찾을 수 없습니다.', 'danger')
        return redirect(url_for('analytics_page'))
    last_game_date = data['timeline'][-1]['game_date'] if data['timeline'] else date.today().strftime('%Y-%m-%d')
    pname = data['player']['name']
    doc_title = f"WBC_전력분석리포트_{last_game_date}_{pname}"
    return render_template('report_player.html', reports=[data], is_single=True, doc_title=doc_title, last_game_date=last_game_date, fmt_date=fmt_date)

@app.route('/report/all')
def report_all():
    conn = get_db()
    players = conn.execute('SELECT id FROM players WHERE is_active=1 ORDER BY team, name').fetchall()
    latest_game = conn.execute('SELECT game_date FROM games ORDER BY game_date DESC, id DESC LIMIT 1').fetchone()
    conn.close()
    last_game_date = latest_game['game_date'] if latest_game else date.today().strftime('%Y-%m-%d')
    reports = []
    for p in players:
        d = get_player_report_data(p['id'])
        if d and d['total_games'] > 0:
            reports.append(d)
    doc_title = f"WBC_전체선수_전력분석리포트_{last_game_date}"
    return render_template('report_player.html', reports=reports, is_single=False, doc_title=doc_title, last_game_date=last_game_date, fmt_date=fmt_date)

if __name__ == '__main__':
    init_db()
    print('\n' + '='*52)
    print(' [W.B.C Screen Baseball Management System]')
    print(' World Believers Club')
    print('='*52)
    print(' * Web URL    : http://localhost:5000')
    print(' * Mobile URL : http://[YOUR-PC-IP]:5000')
    print(' * Stop server: Press Ctrl+C')
    print('='*52 + '\n')
    app.run(debug=True, use_reloader=True, host='0.0.0.0', port=5000)