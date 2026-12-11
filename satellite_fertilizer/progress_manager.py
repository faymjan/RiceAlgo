import uuid
import time
import json
import os
import threading

from algorithm_runtime.task_cancellation import (
    is_cancel_status,
    is_terminal_status,
    mark_cancelled_state,
    request_cancel_state,
)

# Redis is optional at runtime; we'll fall back to in-memory if it's not available.
try:
    import redis  # type: ignore
except Exception:  # pragma: no cover
    redis = None


# Redis 配置 (上线时可通过环境变量注入)
REDIS_HOST = os.environ.get('REDIS_HOST', '127.0.0.1')
REDIS_PORT = int(os.environ.get('REDIS_PORT', 6379))
REDIS_DB = int(os.environ.get('REDIS_DB', 0))
REDIS_URL = os.environ.get('REDIS_URL', '').strip()


class RedisProgressManager:
    """工业级任务进度管理器 (基于 Redis)."""

    def __init__(self):
        if redis is None:
            raise RuntimeError('redis package not installed')

        if REDIS_URL:
            # from_url builds its own pool
            self.redis = redis.Redis.from_url(REDIS_URL, decode_responses=True)
        else:
            pool = redis.ConnectionPool(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, decode_responses=True)
            self.redis = redis.Redis(connection_pool=pool)

        self.ttl = int(os.environ.get('PROGRESS_TTL_SECONDS', '86400'))  # default 24h

    def _key(self, tid: str) -> str:
        return f"rice_task:{tid}"

    def _lock_key(self, tid: str) -> str:
        return f"lock:rice_task:{tid}"

    def create_task(self) -> str:
        tid = uuid.uuid4().hex
        now_str = time.strftime('%H:%M:%S')
        task = {
            'progress': 0,
            'status': 'running',
            'message': '任务已创建，准备解析影像数据...',
            'logs': [{'time': now_str, 'msg': '任务已创建，准备解析影像数据...'}],
            'current_stage_idx': 0,
            'result': None,
            'error': None,
            'start_time': time.time(),
        }
        self.redis.setex(self._key(tid), self.ttl, json.dumps(task, ensure_ascii=False))
        return tid

    def update(self, tid: str, progress: int | None = None, message: str | None = None, stage_idx: int | None = None):
        key = self._key(tid)
        with self.redis.lock(self._lock_key(tid), timeout=10, blocking_timeout=5):
            data = self.redis.get(key)
            if not data:
                return
            task = json.loads(data)
            if is_terminal_status(task.get('status')) or is_cancel_status(task.get('status')):
                return
            if progress is not None:
                task['progress'] = max(0, min(100, int(progress)))
            if stage_idx is not None:
                task['current_stage_idx'] = stage_idx
            if message:
                task['message'] = message
                if not task.get('logs') or task['logs'][-1].get('msg') != message:
                    task.setdefault('logs', []).append({'time': time.strftime('%H:%M:%S'), 'msg': message})
                    if len(task['logs']) > 50:
                        task['logs'].pop(0)
            self.redis.setex(key, self.ttl, json.dumps(task, ensure_ascii=False))

    def finish(self, tid: str, result: dict):
        key = self._key(tid)
        with self.redis.lock(self._lock_key(tid), timeout=10, blocking_timeout=5):
            data = self.redis.get(key)
            if not data:
                return
            task = json.loads(data)
            if task.get('cancel_requested') or is_cancel_status(task.get('status')):
                mark_cancelled_state(task)
            elif not is_terminal_status(task.get('status')):
                task['progress'] = 100
                task['status'] = 'success'
                task['message'] = '✅ 处方生成已完成！'
                task['current_stage_idx'] = 3
                task.setdefault('logs', []).append({'time': time.strftime('%H:%M:%S'), 'msg': '✅ 处方生成已完成！'})
                task['result'] = result
                task['finished_at'] = time.time()
            self.redis.setex(key, self.ttl, json.dumps(task, ensure_ascii=False))

    def fail(self, tid: str, error_msg: str):
        key = self._key(tid)
        with self.redis.lock(self._lock_key(tid), timeout=10, blocking_timeout=5):
            data = self.redis.get(key)
            if not data:
                return
            task = json.loads(data)
            if task.get('cancel_requested') or is_cancel_status(task.get('status')):
                mark_cancelled_state(task)
            elif not is_terminal_status(task.get('status')):
                task['status'] = 'error'
                task['message'] = error_msg
                task.setdefault('logs', []).append({'time': time.strftime('%H:%M:%S'), 'msg': f'❌ [异常中断] {error_msg}'})
                task['error'] = error_msg
                task['finished_at'] = time.time()
            self.redis.setex(key, self.ttl, json.dumps(task, ensure_ascii=False))

    def get(self, tid: str) -> dict | None:
        data = self.redis.get(self._key(tid))
        return json.loads(data) if data else None

    def request_cancel(self, tid: str) -> dict | None:
        key = self._key(tid)
        with self.redis.lock(self._lock_key(tid), timeout=10, blocking_timeout=5):
            data = self.redis.get(key)
            if not data:
                return None
            task = json.loads(data)
            outcome = request_cancel_state(task)
            self.redis.setex(key, self.ttl, json.dumps(task, ensure_ascii=False))
            return outcome

    def is_cancel_requested(self, tid: str) -> bool:
        task = self.get(tid)
        return bool(task and (task.get('cancel_requested') or is_cancel_status(task.get('status'))))

    def mark_cancelled(self, tid: str, message: str = '任务已取消') -> bool:
        key = self._key(tid)
        with self.redis.lock(self._lock_key(tid), timeout=10, blocking_timeout=5):
            data = self.redis.get(key)
            if not data:
                return False
            task = json.loads(data)
            if is_terminal_status(task.get('status')) and not is_cancel_status(task.get('status')):
                return False
            mark_cancelled_state(task, message=message)
            self.redis.setex(key, self.ttl, json.dumps(task, ensure_ascii=False))
            return True

    def cleanup(self, max_age_seconds: int = 3600):
        # Redis TTL handles cleanup
        return None


class _InMemoryProgressManager:
    """Fallback progress manager when Redis isn't available (tests/local dev).

    Note: for backwards compatibility with existing tests, we expose a `_tasks` dict
    and persist states to disk under resources/tmp/progress_state.
    """

    def __init__(self):
        self._tasks: dict[str, dict] = {}
        self._lock = threading.RLock()
        self._state_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'tmp', 'progress_state')
        os.makedirs(self._state_dir, exist_ok=True)

    def _state_path(self, tid: str) -> str:
        return os.path.join(self._state_dir, f'{tid}.json')

    def _save_state(self, tid: str) -> None:
        task = self._tasks.get(tid)
        if not task:
            return
        try:
            with open(self._state_path(tid), 'w', encoding='utf-8') as f:
                json.dump(task, f, ensure_ascii=False)
        except Exception:
            return

    def _load_state(self, tid: str) -> dict | None:
        path = self._state_path(tid)
        if not os.path.exists(path):
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                task = json.load(f)
            if isinstance(task, dict):
                self._tasks[tid] = task
                return task
        except Exception:
            return None
        return None

    def create_task(self) -> str:
        tid = uuid.uuid4().hex
        now_str = time.strftime('%H:%M:%S')
        self._tasks[tid] = {
            'progress': 0,
            'status': 'running',
            'message': '任务已创建，准备解析影像数据...',
            'logs': [{'time': now_str, 'msg': '任务已创建，准备解析影像数据...'}],
            'current_stage_idx': 0,
            'result': None,
            'error': None,
            'start_time': time.time(),
        }
        self._save_state(tid)
        return tid

    def update(self, tid: str, progress: int | None = None, message: str | None = None, stage_idx: int | None = None):
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            if not task or is_terminal_status(task.get('status')) or is_cancel_status(task.get('status')):
                return
            if progress is not None:
                task['progress'] = max(0, min(100, int(progress)))
            if stage_idx is not None:
                task['current_stage_idx'] = stage_idx
            if message:
                task['message'] = message
                if not task['logs'] or task['logs'][-1]['msg'] != message:
                    task['logs'].append({'time': time.strftime('%H:%M:%S'), 'msg': message})
                    if len(task['logs']) > 50:
                        task['logs'].pop(0)
            self._save_state(tid)

    def finish(self, tid: str, result: dict):
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            if not task:
                return
            if task.get('cancel_requested') or is_cancel_status(task.get('status')):
                mark_cancelled_state(task)
            elif not is_terminal_status(task.get('status')):
                task['progress'] = 100
                task['status'] = 'success'
                task['message'] = '✅ 处方生成已完成！'
                task['current_stage_idx'] = 3
                task['logs'].append({'time': time.strftime('%H:%M:%S'), 'msg': '✅ 处方生成已完成！'})
                task['result'] = result
                task['finished_at'] = time.time()
            self._save_state(tid)

    def fail(self, tid: str, error_msg: str):
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            if not task:
                return
            if task.get('cancel_requested') or is_cancel_status(task.get('status')):
                mark_cancelled_state(task)
            elif not is_terminal_status(task.get('status')):
                task['status'] = 'error'
                task['message'] = error_msg
                task['logs'].append({'time': time.strftime('%H:%M:%S'), 'msg': f'❌ [异常中断] {error_msg}'})
                task['error'] = error_msg
                task['finished_at'] = time.time()
            self._save_state(tid)

    def get(self, tid: str) -> dict | None:
        return self._tasks.get(tid) or self._load_state(tid)

    def request_cancel(self, tid: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            if task is None:
                return None
            outcome = request_cancel_state(task)
            self._save_state(tid)
            return outcome

    def is_cancel_requested(self, tid: str) -> bool:
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            return bool(task and (task.get('cancel_requested') or is_cancel_status(task.get('status'))))

    def mark_cancelled(self, tid: str, message: str = '任务已取消') -> bool:
        with self._lock:
            task = self._tasks.get(tid) or self._load_state(tid)
            if task is None:
                return False
            if is_terminal_status(task.get('status')) and not is_cancel_status(task.get('status')):
                return False
            mark_cancelled_state(task, message=message)
            self._save_state(tid)
            return True

    def cleanup(self, max_age_seconds: int = 3600):
        now = time.time()
        to_del = [tid for tid, v in self._tasks.items() if now - float(v.get('start_time', now)) > max_age_seconds]
        for tid in to_del:
            self._tasks.pop(tid, None)
            try:
                os.remove(self._state_path(tid))
            except OSError:
                pass


def _build_progress_manager():
    # Allow forcing in-memory for tests
    if os.environ.get('PROGRESS_BACKEND', '').lower() in {'memory', 'mem', 'inmemory'}:
        return _InMemoryProgressManager()

    if redis is None:
        return _InMemoryProgressManager()

    try:
        mgr = RedisProgressManager()
        # ping on start to fail-fast to fallback
        mgr.redis.ping()
        return mgr
    except Exception:
        return _InMemoryProgressManager()


progress_manager = _build_progress_manager()

