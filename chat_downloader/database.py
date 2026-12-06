"""数据库管理模块，支持 PostgreSQL、MySQL 和 SQLite"""
import os
import re
import sqlite3
from urllib.parse import urlparse, unquote
from .debugging import log


class DatabaseManager:
    """数据库操作管理类，负责解析数据库 URL、自动建库建表以及写入聊天与表情数据"""

    def __init__(self, db_url):
        self.db_url = db_url
        self.db_type = None
        self.conn = None
        self.cursor = None
        self.delete_old = True
        self._connect()
        self._ensure_tables()

    def _parse_url(self):
        """解析数据库连接 URL"""
        parsed = urlparse(self.db_url)
        scheme = (parsed.scheme or '').lower().split('+')[0]
        if scheme in ('postgres', 'postgresql'):
            return {
                'type': 'postgresql',
                'host': parsed.hostname or 'localhost',
                'port': parsed.port or 5432,
                'user': unquote(parsed.username) if parsed.username else None,
                'password': unquote(parsed.password) if parsed.password else None,
                'database': parsed.path.lstrip('/')
            }
        elif scheme == 'mysql':
            return {
                'type': 'mysql',
                'host': parsed.hostname or 'localhost',
                'port': parsed.port or 3306,
                'user': unquote(parsed.username) if parsed.username else 'root',
                'password': unquote(parsed.password) if parsed.password else '',
                'database': parsed.path.lstrip('/')
            }
        elif scheme == 'sqlite':
            # 兼容 sqlite:///relative.db、sqlite:////abs.db、sqlite:///C:/a.db、sqlite:///:memory:
            raw_path = self.db_url.split('://', 1)[1]
            if raw_path == ':memory:' or raw_path == '/:memory:':
                db_path = ':memory:'
            elif raw_path.startswith('/') and len(raw_path) > 2 and raw_path[2] == ':':
                db_path = raw_path[1:]
            elif raw_path.startswith('//'):
                db_path = raw_path[1:]
            elif raw_path.startswith('/'):
                db_path = raw_path[1:]
            else:
                db_path = raw_path
            return {'type': 'sqlite', 'database': db_path or 'chat_downloader.db'}
        else:
            raise ValueError(f'不支持的数据库类型: {parsed.scheme}')

    @staticmethod
    def _validate_identifier(name):
        """校验数据库名合法性，防止 SQL 注入"""
        if not name or not re.match(r'^[A-Za-z0-9_$-]+$', name):
            raise ValueError(f'非法的数据库名称: {name}')
        return name

    def _connect(self):
        """连接数据库，如目标数据库不存在则自动创建"""
        cfg = self._parse_url()
        self.db_type = cfg['type']

        if self.db_type == 'postgresql':
            import psycopg2
            dbname = self._validate_identifier(cfg['database'])
            try:
                self.conn = psycopg2.connect(host=cfg['host'], port=cfg['port'], user=cfg['user'], password=cfg['password'], dbname=dbname)
            except psycopg2.OperationalError as e:
                if 'does not exist' not in str(e):
                    raise
                # 连接到默认 postgres 库检查并创建目标数据库
                tmp_conn = psycopg2.connect(host=cfg['host'], port=cfg['port'], user=cfg['user'], password=cfg['password'], dbname='postgres')
                tmp_conn.autocommit = True
                with tmp_conn.cursor() as tmp_cur:
                    tmp_cur.execute('SELECT 1 FROM pg_database WHERE datname = %s', (dbname,))
                    if tmp_cur.fetchone() is None:
                        tmp_cur.execute(f'CREATE DATABASE "{dbname}"')
                        log('info', f'已自动创建 PostgreSQL 数据库: {dbname}')
                tmp_conn.close()
                self.conn = psycopg2.connect(host=cfg['host'], port=cfg['port'], user=cfg['user'], password=cfg['password'], dbname=dbname)
            self.cursor = self.conn.cursor()

        elif self.db_type == 'mysql':
            dbname = self._validate_identifier(cfg['database'])
            driver = self._get_mysql_driver()
            self.conn = driver.connect(host=cfg['host'], port=cfg['port'], user=cfg['user'], password=cfg['password'], charset='utf8mb4')
            self.cursor = self.conn.cursor()
            self.cursor.execute(f'CREATE DATABASE IF NOT EXISTS `{dbname}` DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
            self.cursor.execute(f'USE `{dbname}`')
            self.conn.commit()

        elif self.db_type == 'sqlite':
            db_path = cfg['database']
            if db_path != ':memory:':
                parent = os.path.dirname(db_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
            self.conn = sqlite3.connect(db_path)
            self.cursor = self.conn.cursor()

    @staticmethod
    def _get_mysql_driver():
        """获取可用的 MySQL 驱动（优先 pymysql，其次 mysql.connector）"""
        try:
            import pymysql
            return pymysql
        except ImportError:
            import mysql.connector
            return mysql.connector

    @property
    def _ph(self):
        """返回当前数据库驱动对应的参数占位符"""
        return '?' if self.db_type == 'sqlite' else '%s'

    def _ensure_tables(self):
        """检测并自动创建数据表（live_chat_data、living_chat_data、emotes_data）"""
        chat_tables = ('live_chat_data', 'living_chat_data')
        if self.db_type == 'postgresql':
            for tbl in chat_tables:
                self.cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS {tbl} (
                        id BIGSERIAL PRIMARY KEY,
                        live_date VARCHAR(30) DEFAULT NULL,
                        author_image VARCHAR(400) DEFAULT NULL,
                        author_name VARCHAR(60) DEFAULT NULL,
                        author_id VARCHAR(60) DEFAULT NULL,
                        message VARCHAR(600) DEFAULT NULL,
                        sc_info VARCHAR(30) DEFAULT NULL,
                        sc_amount VARCHAR(30) DEFAULT NULL,
                        time_in_seconds NUMERIC(11, 3) DEFAULT NULL,
                        time_text VARCHAR(30) DEFAULT NULL,
                        timestamp BIGINT,
                        emotes_count BIGINT DEFAULT 0,
                        blocked SMALLINT DEFAULT 0
                    )
                """)
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS emotes_data (
                    id BIGSERIAL PRIMARY KEY,
                    emotes_id VARCHAR(60) DEFAULT NULL,
                    images VARCHAR(120) DEFAULT NULL,
                    is_custom_emoji BOOLEAN,
                    name VARCHAR(60) DEFAULT NULL,
                    in_use BOOLEAN DEFAULT FALSE
                )
            """)
        elif self.db_type == 'mysql':
            for tbl in chat_tables:
                self.cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS {tbl} (
                        id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                        live_date VARCHAR(30) DEFAULT NULL,
                        author_image VARCHAR(400) DEFAULT NULL,
                        author_name VARCHAR(60) DEFAULT NULL,
                        author_id VARCHAR(60) DEFAULT NULL,
                        message VARCHAR(600) DEFAULT NULL,
                        sc_info VARCHAR(30) DEFAULT NULL,
                        sc_amount VARCHAR(30) DEFAULT NULL,
                        time_in_seconds DECIMAL(11, 3) DEFAULT NULL,
                        time_text VARCHAR(30) DEFAULT NULL,
                        timestamp BIGINT,
                        emotes_count BIGINT DEFAULT 0,
                        blocked SMALLINT DEFAULT 0
                    ) DEFAULT CHARSET=utf8mb4
                """)
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS emotes_data (
                    id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                    emotes_id VARCHAR(60) DEFAULT NULL,
                    images VARCHAR(120) DEFAULT NULL,
                    is_custom_emoji BOOLEAN,
                    name VARCHAR(60) DEFAULT NULL,
                    in_use BOOLEAN DEFAULT FALSE
                ) DEFAULT CHARSET=utf8mb4
            """)
        elif self.db_type == 'sqlite':
            for tbl in chat_tables:
                self.cursor.execute(f"""
                    CREATE TABLE IF NOT EXISTS {tbl} (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        live_date VARCHAR(30) DEFAULT NULL,
                        author_image VARCHAR(400) DEFAULT NULL,
                        author_name VARCHAR(60) DEFAULT NULL,
                        author_id VARCHAR(60) DEFAULT NULL,
                        message VARCHAR(600) DEFAULT NULL,
                        sc_info VARCHAR(30) DEFAULT NULL,
                        sc_amount VARCHAR(30) DEFAULT NULL,
                        time_in_seconds NUMERIC(11, 3) DEFAULT NULL,
                        time_text VARCHAR(30) DEFAULT NULL,
                        timestamp BIGINT,
                        emotes_count BIGINT DEFAULT 0,
                        blocked SMALLINT DEFAULT 0
                    )
                """)
            self.cursor.execute("""
                CREATE TABLE IF NOT EXISTS emotes_data (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    emotes_id VARCHAR(60) DEFAULT NULL,
                    images VARCHAR(120) DEFAULT NULL,
                    is_custom_emoji BOOLEAN,
                    name VARCHAR(60) DEFAULT NULL,
                    in_use BOOLEAN DEFAULT 0
                )
            """)
        self.conn.commit()

    @staticmethod
    def _truncate(val, max_len):
        """按字段最大长度安全截断字符串，避免数据库报超长错误"""
        if val is None:
            return None
        s = str(val)
        return s[:max_len] if len(s) > max_len else s

    def insert_emotes_data(self, emotes):
        """写入表情包数据（去重）"""
        ph = self._ph
        for emote in emotes:
            try:
                emote_id = self._truncate(emote.get('id'), 60)
                images = emote.get('images')
                image_url = self._truncate(images[0].get('url') if images else '', 120)
                is_custom = bool(emote.get('is_custom_emoji'))
                emote_name = self._truncate((emote.get('name') or '').replace(':', ''), 60)
                self.cursor.execute(f'SELECT 1 FROM emotes_data WHERE name = {ph}', (emote_name,))
                if self.cursor.fetchone() is None:
                    self.cursor.execute(
                        f'INSERT INTO emotes_data (emotes_id, images, is_custom_emoji, name) VALUES ({ph}, {ph}, {ph}, {ph})',
                        (emote_id, image_url, is_custom, emote_name)
                    )
            except Exception as e:
                self.conn.rollback()
                log('error', f'emote 插入失败: {e}')

    def insert_message(self, live_date, message):
        """将单条聊天消息写入数据库"""
        ph = self._ph
        try:
            author = message.get('author') or {}
            display_name = author.get('display_name')
            name = author.get('name')
            author_id = author.get('id')
            if not name:
                name = author_id
            author_images = author.get('images')
            author_image = author_images[0]['url'] if author_images else None

            message_text = message.get('message')
            time_in_seconds = message.get('time_in_seconds')
            time_text = message.get('time_text')
            timestamp = message.get('timestamp')
            money = message.get('money')
            emotes = message.get('emotes')
            emotes_count = len(emotes) if emotes else 0
            if emotes:
                self.insert_emotes_data(emotes)

            # 解析打赏/SC金额信息
            sc_info = None
            sc_amount = None
            if money:
                color = message.get('header_background_colour') or message.get('background_colour') or ''
                sc_info = f"{money.get('text', '').replace(' ', ' ')} {color}".strip()
                sc_amount = f"{money.get('currency') or ''} {money.get('amount') if money.get('amount') is not None else ''}".strip()

            # 直播实时弹幕无时间偏移，写入 living_chat_data；录播弹幕写入 live_chat_data
            if time_in_seconds is None:
                table = 'living_chat_data'
                if self.delete_old:
                    self.cursor.execute(f'DELETE FROM living_chat_data WHERE live_date = {ph} AND timestamp >= {ph}', (self._truncate(live_date, 30), timestamp))
                    self.conn.commit()
                    self.delete_old = False
            else:
                table = 'live_chat_data'

            sql = f"""
                INSERT INTO {table} (
                    live_date, author_image, author_name, author_id, message,
                    sc_info, sc_amount, time_in_seconds, time_text, timestamp, emotes_count
                ) VALUES ({', '.join([ph] * 11)})
            """
            values = (
                self._truncate(live_date, 30),
                self._truncate(author_image, 400),
                self._truncate(display_name or name or author_id, 60),
                self._truncate(author_id, 60),
                self._truncate(message_text, 600),
                self._truncate(sc_info, 30),
                self._truncate(sc_amount, 30),
                time_in_seconds,
                self._truncate(time_text, 30),
                timestamp,
                emotes_count
            )
            self.cursor.execute(sql, values)
            self.conn.commit()
        except Exception as e:
            self.conn.rollback()
            log('error', f'数据库写入失败: {e}')

    def close(self):
        """关闭数据库连接"""
        if self.cursor is not None:
            try:
                self.cursor.close()
            except Exception:
                pass
            self.cursor = None
        if self.conn is not None:
            try:
                self.conn.close()
            except Exception:
                pass
            self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()