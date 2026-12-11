import threading, uuid, time
from datetime import datetime

from algorithm_runtime.task_cancellation import (
    is_cancel_status,
    is_terminal_status,
    mark_cancelled_state,
    request_cancel_state,
)

class ProgressManager:
    """简单的内存任务进度管理器 (线程安全)."""
    def __init__(self, *, ttl_seconds: int = 3600, max_tasks: int = 256, max_logs_per_task: int = 200):
        self._lock = threading.RLock()
        self._tasks = {}
        self._ttl_seconds = max(60, int(ttl_seconds))
        self._max_tasks = max(16, int(max_tasks))
        self._max_logs_per_task = max(20, int(max_logs_per_task))

    def _now_str(self):
        return datetime.now().strftime('%H:%M:%S')

    def _trim_logs(self, task: dict):
        logs = task.get('logs') or []
        if len(logs) > self._max_logs_per_task:
            task['logs'] = logs[-self._max_logs_per_task:]

    def _build_default_stages(self) -> list[dict]:
        return [
            {'name': '影像预处理', 'status': 'wait'},
            {'name': '长势反演', 'status': 'wait'},
            {'name': '智能决策', 'status': 'wait'},
            {'name': '成果渲染', 'status': 'wait'},
        ]

    def _apply_stage_locked(self, task: dict, stage: int | None):
        if stage is None:
            return
        stages = task.get('stages')
        if not isinstance(stages, list) or len(stages) != 4:
            stages = self._build_default_stages()
            task['stages'] = stages
        try:
            sidx = max(0, min(3, int(stage)))
        except Exception:
            return
        for idx in range(4):
            if idx < sidx:
                stages[idx]['status'] = 'finish'
            elif idx == sidx:
                stages[idx]['status'] = 'process'
            elif stages[idx].get('status') not in {'error'}:
                stages[idx]['status'] = 'wait'
        task['current_stage'] = sidx

    def _cleanup_locked(self, now: float | None = None):
        now = time.time() if now is None else float(now)
        to_del = []
        for tid, v in self._tasks.items():
            finished_at = v.get('finished_at') or v.get('start_time') or now
            if is_terminal_status(v.get('status')) and (now - float(finished_at)) > self._ttl_seconds:
                to_del.append(tid)
            elif (now - float(v.get('start_time') or now)) > max(self._ttl_seconds * 6, self._ttl_seconds + 3600):
                to_del.append(tid)
        for tid in to_del:
            self._tasks.pop(tid, None)
        if len(self._tasks) > self._max_tasks:
            ranked = sorted(
                self._tasks.items(),
                key=lambda item: (item[1].get('status') == 'running', item[1].get('finished_at') or item[1].get('start_time') or 0.0),
            )
            overflow = len(self._tasks) - self._max_tasks
            for tid, _task in ranked[:overflow]:
                self._tasks.pop(tid, None)

    def create_task(self):
        tid = uuid.uuid4().hex
        with self._lock:
            self._cleanup_locked()
            self._tasks[tid] = {
                'progress': 0,
                'status': 'running',
                'message': '任务已创建',
                'logs': [{'time': self._now_str(), 'msg': '任务已创建，准备解析影像数据...'}],
                'stages': self._build_default_stages(),
                'current_stage': 0,
                'result': None,
                'error': None,
                'start_time': time.time(),
                'finished_at': None,
            }
        return tid

    def update(self, tid, progress=None, message=None, stage=None):
        with self._lock:
            if tid not in self._tasks:
                return
            if is_terminal_status(self._tasks[tid].get('status')) or is_cancel_status(self._tasks[tid].get('status')):
                return
            if progress is not None:
                self._tasks[tid]['progress'] = max(0, min(100, int(progress)))
            if message:
                self._tasks[tid]['message'] = message
                if not self._tasks[tid]['logs'] or self._tasks[tid]['logs'][-1]['msg'] != message:
                    self._tasks[tid]['logs'].append({
                        'time': self._now_str(),
                        'msg': message
                    })
                    self._trim_logs(self._tasks[tid])
            self._apply_stage_locked(self._tasks[tid], stage)

    def finish(self, tid, result):
        with self._lock:
            if tid in self._tasks:
                if is_cancel_status(self._tasks[tid].get('status')) or self._tasks[tid].get('cancel_requested'):
                    mark_cancelled_state(self._tasks[tid])
                    self._tasks[tid]['finished_at'] = time.time()
                    return
                self._tasks[tid]['progress'] = 100
                self._tasks[tid]['status'] = 'success'
                self._tasks[tid]['message'] = '生成完成'
                self._tasks[tid]['result'] = result
                self._tasks[tid]['finished_at'] = time.time()
                stages = self._tasks[tid].get('stages')
                if isinstance(stages, list):
                    for s in stages:
                        if isinstance(s, dict):
                            s['status'] = 'finish'
                self._tasks[tid]['logs'].append({
                    'time': self._now_str(),
                    'msg': '✅ 诊断任务圆满完成，正在渲染结果...'
                })
                self._trim_logs(self._tasks[tid])
                self._cleanup_locked()

    def fail(self, tid, error_msg):
        with self._lock:
            if tid in self._tasks:
                if is_cancel_status(self._tasks[tid].get('status')) or self._tasks[tid].get('cancel_requested'):
                    mark_cancelled_state(self._tasks[tid])
                    self._tasks[tid]['finished_at'] = time.time()
                    return
                self._tasks[tid]['status'] = 'error'
                self._tasks[tid]['message'] = error_msg
                self._tasks[tid]['error'] = error_msg
                self._tasks[tid]['finished_at'] = time.time()
                stages = self._tasks[tid].get('stages')
                cur = self._tasks[tid].get('current_stage')
                if isinstance(stages, list) and isinstance(cur, int) and 0 <= cur < len(stages):
                    stages[cur]['status'] = 'error'
                self._tasks[tid]['logs'].append({
                    'time': self._now_str(),
                    'msg': f'❌ 任务异常终止: {error_msg}'
                })
                self._trim_logs(self._tasks[tid])
                self._cleanup_locked()

    def get(self, tid):
        # NOTE: Some parts of the codebase/tests expect a live dict that can be mutated
        # (e.g. setting start_time). Returning a deepcopy breaks those expectations.
        with self._lock:
            return self._tasks.get(tid)

    def request_cancel(self, tid: str) -> dict | None:
        with self._lock:
            task = self._tasks.get(tid)
            if task is None:
                return None
            outcome = request_cancel_state(task)
            if outcome.get('terminal') and outcome.get('status') == 'CANCELLED':
                mark_cancelled_state(task)
                task['finished_at'] = time.time()
            return outcome

    def is_cancel_requested(self, tid: str) -> bool:
        with self._lock:
            task = self._tasks.get(tid)
            return bool(task and (task.get('cancel_requested') or is_cancel_status(task.get('status'))))

    def mark_cancelled(self, tid: str, message: str = '任务已取消') -> bool:
        with self._lock:
            task = self._tasks.get(tid)
            if task is None:
                return False
            if is_terminal_status(task.get('status')) and not is_cancel_status(task.get('status')):
                return False
            mark_cancelled_state(task, message=message)
            task['finished_at'] = time.time()
            return True

    def attach_result_meta(self, tid: str, meta: dict):
        """Attach/merge lightweight metadata into task['result'].

        This is used by the web layer to store bookkeeping info (e.g. _tmp_dir) needed for progress syncing.
        """
        if not isinstance(meta, dict):
            return
        with self._lock:
            if tid not in self._tasks:
                return
            cur = self._tasks[tid].get('result')
            if not isinstance(cur, dict):
                cur = {}
            cur.update(meta)
            self._tasks[tid]['result'] = cur

    def cleanup(self, max_age_seconds=None):
        with self._lock:
            if max_age_seconds is not None:
                self._ttl_seconds = max(60, int(max_age_seconds))
            self._cleanup_locked()

progress_manager = ProgressManager()
