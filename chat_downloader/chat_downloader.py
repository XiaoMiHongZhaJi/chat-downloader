"""chat_downloader 主模块"""
import re
import sys
import itertools
import time
from urllib.parse import urlparse
from requests.exceptions import RequestException, ConnectionError

from .metadata import __version__
from .sites.common import SiteDefault, BaseChatDownloader
from .sites import get_all_sites
from .formatting.format import ItemFormatter
from .utils.core import get_default_args, update_dict_without_overwrite
from .utils.timed_utils import TimedGenerator
from .debugging import log, set_testing_mode, TestingModes, TestingException
from .output.continuous_write import ContinuousWriter
from .database import DatabaseManager
from .errors import URLNotProvided, SiteNotSupported, InvalidURL, ChatDownloaderError, ChatGeneratorError, ParsingError


def _is_stream_ended(chat):
    """判断直播是否已结束"""
    status = getattr(chat, 'status', None)
    is_live = getattr(chat, 'is_live', None)
    return status == 'past' or (is_live is False and status != 'upcoming')


def _resolve_live_date(chat, live_date=None):
    """获取直播日期：传入则直接使用；未传入且直播已结束则取开播日期，否则取当前日期"""
    if live_date:
        return live_date
    start_time = getattr(chat, 'start_time', None)
    if _is_stream_ended(chat) and start_time:
        ts = start_time / 1e6 if start_time > 1e12 else start_time
        return time.strftime('%Y-%m-%d', time.localtime(ts))
    return time.strftime('%Y-%m-%d', time.localtime(time.time()))


def _build_default_output(chat, site_object, live_date):
    """生成默认的 JSON 输出文件名"""
    site_name = (getattr(site_object, '_NAME', '') or '').lower()
    chat_id = getattr(chat, 'id', None) or getattr(chat, 'original_video_id', '') or 'chat'
    if 'youtube' in site_name:
        return f'{live_date}_{chat_id}.json' if _is_stream_ended(chat) else f'{live_date}_{chat_id}_living.json'
    if 'twitch' in site_name:
        return f'{live_date}_{chat_id}_twitch.json'
    return f'{live_date}_{chat_id}.json'


def _format_seconds(seconds):
    """将秒数格式化为 HH:MM:SS"""
    if seconds is None:
        return '--:--:--'
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f'{h:02d}:{m:02d}:{sec:02d}'


def _render_progress(count, start_ts, time_in_seconds=None, duration=None, finished=False):
    """生成底部进度条文本"""
    elapsed = max(time.time() - start_ts, 0.001)
    speed = count / elapsed
    if duration and duration > 0 and (time_in_seconds is not None or finished):
        pct = 100.0 if finished else min(max(time_in_seconds / duration * 100, 0.0), 100.0)
        filled = int(20 * pct // 100)
        bar = '=' * filled + '-' * (20 - filled)
        cur_str = _format_seconds(duration if finished else time_in_seconds)
        dur_str = _format_seconds(duration)
        return f'[{bar}] {pct:5.1f}% | {count}条 | {cur_str}/{dur_str} | {speed:.0f}条/s'
    cur_str = _format_seconds(time_in_seconds) if time_in_seconds is not None else '--:--:--'
    status = '已完成' if finished else '下载中'
    return f'{status} | {count}条 | {cur_str} | {speed:.0f}条/s'


class ChatDownloader:
    """用于创建会话并下载聊天消息的核心类"""

    def __init__(self, headers=None, cookies=None, proxy=None):
        """初始化请求会话参数

        :param headers: 后续请求使用的请求头，默认为 None
        :param cookies: Cookies 文件路径，默认为 None
        :param proxy: 代理地址（支持 HTTP/HTTPS/SOCKS），传入空字符串表示直连，默认为 None
        """
        self.init_params = locals()
        self.init_params.pop('self')
        log('debug', f'Python version: {sys.version}')
        log('debug', f'Program version: {__version__}')
        log('debug', f'Initialisation parameters: {self.init_params}')
        self.sessions = {}

    def get_chat(self, url=None, start_time=None, end_time=None, max_attempts=15,
                 retry_timeout=None, interruptible_retry=True, timeout=None,
                 inactivity_timeout=None, max_messages=None,
                 message_groups=SiteDefault('message_groups'), message_types=None,
                 # 输出相关参数
                 output=None, overwrite=None, sort_keys=True, indent=4,
                 live_date=None, database=None,
                 # 格式化参数
                 format=SiteDefault('format'), format_file=None,
                 # YouTube 参数
                 chat_type='live', ignore=None,
                 # Twitch 参数
                 message_receive_timeout=1, buffer_size=4096):
        """根据 URL 获取直播、录播或切片的聊天生成器对象

        :param url: 直播、录播或切片的 URL，默认为 None
        :param start_time: 开始时间（秒或 hh:mm:ss），默认从头开始
        :param end_time: 结束时间（秒或 hh:mm:ss），默认到结束为止
        :param max_attempts: 获取聊天消息的最大重试次数，默认 15
        :param retry_timeout: 重试等待秒数，负数表示等待用户输入，默认指数退避
        :param interruptible_retry: 是否允许跳过等待立即重试，默认 True
        :param timeout: 运行超时时间（秒），默认不限制
        :param inactivity_timeout: 无新消息超时时间（秒），默认不限制
        :param max_messages: 最大获取消息条数，默认不限制
        :param message_groups: 要包含的消息组列表（站点预设分组）
        :param message_types: 要包含的消息类型列表，默认 None
        :param output: 输出文件路径，默认按规则自动生成 JSON 文件
        :param overwrite: 是否覆盖已有输出文件（False 为追加），默认 None
        :param sort_keys: 输出 JSON 时是否按键排序，默认 True
        :param indent: JSON 缩进空格数，默认 4
        :param live_date: 直播日期（YYYY-MM-DD），默认自动获取
        :param database: 数据库连接 URL，默认 None
        :param format: 控制台输出格式化模板名，默认使用站点预设
        :param format_file: 自定义格式化模板文件路径，默认 None
        :param chat_type: YouTube 聊天类型（live 或 top），默认 live
        :param ignore: 要忽略的视频 ID 列表，默认 None
        :param message_receive_timeout: Twitch 请求新消息的间隔秒数，默认 1
        :param buffer_size: Twitch 接收消息的缓冲区大小，默认 4096
        :return: 对应的 Chat 对象
        """
        if not url:
            raise URLNotProvided('未提供 URL。')

        raw_url = url.strip()
        parsed_raw = urlparse(raw_url)
        auto_completed = False
        # 非完整网址且无域名/路径分隔符时，按格式自动补全为 YouTube 或 Twitch 地址
        if not parsed_raw.scheme and not parsed_raw.netloc and not raw_url.startswith('//'):
            if '.' in raw_url or '/' in raw_url:
                url = f'https://{raw_url}'
            elif re.fullmatch(r'[A-Za-z0-9_-]{11}', raw_url):
                # 11位字母/数字/下划线（兼容YouTube ID中的连字符-），识别为 YouTube 视频 ID
                url = f'https://www.youtube.com/watch?v={raw_url}'
            else:
                # 否则作为 Twitch 主播 ID 尝试补全
                url = f'https://www.twitch.tv/{raw_url}'
            auto_completed = True

        original_params = locals()
        original_params.pop('self')
        original_params.pop('raw_url')
        original_params.pop('parsed_raw')
        original_params.pop('auto_completed')

        for site in get_all_sites():
            match_info = site.matches(url)
            if match_info:
                function_name, match = match_info
                self.create_session(site)
                site_object = self.sessions[site.__name__]

                params = {k: site_object.get_site_value(v) for k, v in original_params.items()}
                log('info', f'Site: {site_object._NAME}')
                log('debug', f'Program parameters: {params}')

                get_chat_fn = getattr(site_object, function_name, None)
                if not get_chat_fn:
                    raise NotImplementedError(f'{site.__name__} 未实现 {function_name} 方法。')

                chat = get_chat_fn(match, params)
                log('debug', f'匹配成功: "{match}"，执行 "{site.__name__}.{function_name}"。')
                if chat is None:
                    raise ChatGeneratorError(f'无法在 {site.__name__} 中为 "{url}" 创建有效的聊天生成器')

                if isinstance(params['max_messages'], int):
                    chat.chat = itertools.islice(chat.chat, params['max_messages'])

                if params['timeout'] is not None or params['inactivity_timeout'] is not None:
                    chat.chat = TimedGenerator(chat.chat, params['timeout'], params['inactivity_timeout'])
                    if isinstance(params['timeout'], (float, int)):
                        start = time.time()
                        setattr(chat.chat, 'on_timeout', lambda: log('debug', f'运行超时，已耗时 {time.time() - start} 秒。'))
                    if isinstance(params['inactivity_timeout'], (float, int)):
                        setattr(chat.chat, 'on_inactivity_timeout', lambda: log('debug', f"无新消息超时: {params['inactivity_timeout']} 秒。"))

                formatter = ItemFormatter(params['format_file'])
                chat.format = lambda x: formatter.format(x, format_name=params['format'])
                chat.site = site_object

                # 计算并挂载 live_date；未显式传入 output 时生成默认 JSON 输出文件名
                resolved_live_date = _resolve_live_date(chat, params.get('live_date'))
                chat.live_date = resolved_live_date

                if params['overwrite'] is None:
                    params['overwrite'] = _is_stream_ended(chat)

                if params['output'] is None:
                    params['output'] = _build_default_output(chat, site_object, resolved_live_date)

                if params['output']:
                    chat.attach_writer(ContinuousWriter(params['output'], indent=params['indent'], sort_keys=params['sort_keys'], overwrite=params['overwrite'], lazy_initialise=True))

                log('debug', f'Chat information: {chat.__dict__}')
                log('info', f'Retrieving chat for "{chat.title}". overwrite: {params["overwrite"]}')
                return chat

        parsed = urlparse(url)
        log('debug', str(parsed))
        if parsed.netloc and not auto_completed:
            raise SiteNotSupported(f'不支持的站点: {parsed.netloc}')
        raise InvalidURL(f'无效的 URL 或 ID: "{raw_url}"')

    def create_session(self, chat_downloader_class, overwrite=False):
        """创建并缓存站点会话对象"""
        if not issubclass(chat_downloader_class, BaseChatDownloader):
            raise TypeError(f'类必须继承 BaseChatDownloader: {chat_downloader_class}')
        elif chat_downloader_class == BaseChatDownloader:
            raise TypeError('不能直接使用 BaseChatDownloader 创建会话。')

        session_name = chat_downloader_class.__name__
        log('debug', f'创建会话: {session_name}')
        if session_name not in self.sessions or overwrite:
            self.sessions[session_name] = chat_downloader_class(**self.init_params)
        return self.sessions[session_name]

    def get_session(self, chat_downloader_class):
        """获取已缓存的站点会话"""
        return self.sessions.get(chat_downloader_class.__name__)

    def close(self):
        """关闭所有站点会话"""
        for session in self.sessions.values():
            session.close()
        self.sessions = {}


def run(propagate_interrupt=False, **kwargs):
    """创建会话并执行聊天抓取的主入口函数"""
    if kwargs.get('exit_on_debug'):
        set_testing_mode(TestingModes.EXIT_ON_DEBUG)
    elif kwargs.get('pause_on_debug'):
        set_testing_mode(TestingModes.PAUSE_ON_DEBUG)

    init_param_names = get_default_args(ChatDownloader.__init__)
    program_param_names = get_default_args(ChatDownloader.get_chat)
    update_dict_without_overwrite(kwargs, init_param_names)
    update_dict_without_overwrite(kwargs, program_param_names)

    chat_params = {k: v for k, v in kwargs.items() if k in program_param_names}
    init_params = {k: v for k, v in kwargs.items() if k in init_param_names}

    downloader = ChatDownloader(**init_params)
    db_manager = None
    db_url = chat_params.get('database') or kwargs.get('database')
    if db_url:
        try:
            db_manager = DatabaseManager(db_url)
        except Exception as e:
            db_manager = None
            log('warning', f'数据库连接失败: {e}')

    progress_active = False
    try:
        chat = downloader.get_chat(**chat_params)
        live_date = getattr(chat, 'live_date', None) or time.strftime('%Y-%m-%d', time.localtime(time.time()))
        is_ended = _is_stream_ended(chat)

        # 打印策略：--noprint 禁止打印；--print 强制打印；否则直播已结束默认不打印，其余默认打印
        if kwargs.get('noprint'):
            should_print = False
        elif kwargs.get('print'):
            should_print = True
        elif kwargs.get('quiet'):
            should_print = False
        else:
            should_print = not is_ended

        # 仅在直播已结束且非静默模式下显示底部进度条
        show_progress = is_ended and not kwargs.get('quiet')
        duration = getattr(chat, 'duration', None)
        has_limit = bool(chat_params.get('end_time') or chat_params.get('max_messages'))
        msg_count = 0
        last_time_sec = None
        start_ts = time.time()
        last_render = 0.0

        for message in chat:
            msg_count += 1
            if message.get('time_in_seconds') is not None:
                last_time_sec = message.get('time_in_seconds')
            if db_manager is not None:
                db_manager.insert_message(live_date, message)

            if should_print:
                if progress_active:
                    sys.stderr.write('\r\033[K')
                    sys.stderr.flush()
                    progress_active = False
                chat.print_formatted(message)

            if show_progress:
                now = time.time()
                if msg_count == 1 or now - last_render >= 0.1:
                    sys.stderr.write('\r\033[K' + _render_progress(msg_count, start_ts, last_time_sec, duration))
                    sys.stderr.flush()
                    last_render = now
                    progress_active = True

        if show_progress:
            # 正常结束且未设置截取上限时展示 100% 完成状态，并换行保留最终进度
            final_line = _render_progress(msg_count, start_ts, last_time_sec, duration, finished=(not has_limit))
            sys.stderr.write('\r\033[K' + final_line + '\n')
            sys.stderr.flush()
            progress_active = False

        log('info', 'Finished retrieving chat messages.')
    except (ChatGeneratorError, ParsingError, TestingException) as e:
        if progress_active:
            sys.stderr.write('\n')
        log('error', f'{e}. 请反馈至 https://github.com/xenova/chat-downloader/issues/new/choose')
    except ChatDownloaderError as e:
        if progress_active:
            sys.stderr.write('\n')
        log('error', e)
    except ConnectionError as e:
        if progress_active:
            sys.stderr.write('\n')
        log('error', f'无法建立连接，请检查网络: {e}')
    except RequestException as e:
        if progress_active:
            sys.stderr.write('\n')
        log('error', e)
    except KeyboardInterrupt as e:
        if progress_active:
            sys.stderr.write('\n')
        if propagate_interrupt:
            raise e
        log('error', '用户中断操作 (Keyboard Interrupt)')
    else:
        return
    finally:
        if db_manager is not None:
            db_manager.close()
        downloader.close()

    return 1