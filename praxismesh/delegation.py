"""父 Execution 的有界 Orchestra 子派工；不创建新 Agent、不实现第二套执行循环。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import PurePosixPath

from .core.store import encode
from .tasks import text, texts

MAX_ACTIVE_LEAVES = 4
JOB_FIELDS = {'key', 'goal', 'acceptance', 'context', 'constraints', 'sub', 'files', 'heavy', 'replaces'}


def leaf_scope(files, heavy):
    """规范化叶子声明的独占写范围；None/[] 表示只读约定。声明不是 OS 沙箱。"""
    if type(heavy) is not bool:
        raise ValueError('heavy 必须是明确 bool')
    if files is None:
        return None, heavy
    if not isinstance(files, (list, tuple)) or len(files) > 64:
        raise ValueError('files 必须是至多 64 个工作区相对路径的数组')
    normalized = set()
    for item in files:
        if not isinstance(item, str) or not item.strip() or '\\' in item or '\x00' in item:
            raise ValueError('files 每项必须是非空 POSIX 相对路径')
        path = PurePosixPath(item.strip())
        if path.is_absolute() or '..' in path.parts or str(path) == '.':
            raise ValueError(f'files 必须位于工作区内，不能是绝对路径或含 ..：{item}')
        normalized.add(str(path))
    return (sorted(normalized) or None), heavy


def _overlaps(left, right):
    return left == right or left.startswith(right + '/') or right.startswith(left + '/')


def check_capacity(payload, peers):
    """同一父 Execution 的在途叶子：至多 4 个、独占写范围不重叠、至多一个重作业。"""
    if len(peers) >= MAX_ACTIVE_LEAVES:
        raise ValueError(f'并发额度不足：已有 {len(peers)} 个叶子在途（上限 {MAX_ACTIVE_LEAVES}）；'
                         '等待其终态后再派发，不排队')
    if payload.get('heavy') and any(peer.get('heavy') for peer in peers):
        holder = next(peer['key'] for peer in peers if peer.get('heavy'))
        raise ValueError(f'已有重作业叶子 {holder} 在途；同时只允许一个 heavy 叶子')
    for peer in peers:
        for mine in payload.get('files') or ():
            for theirs in peer.get('files') or ():
                if _overlaps(mine, theirs):
                    raise ValueError(f'写入范围冲突：{mine} 与在途叶子 {peer["key"]} 的 {theirs} 重叠；'
                                     '拆分独占文件或等待其终态')


def _leaf_prompt(goal, acceptance, context, constraints, parent_constraints, instructions,
                 files=None, heavy=False):
    # 只把叶子公开边界、父约束和有效指令交给子 Runtime；不拼接父目标或私有恢复上下文。
    payload = {
        'goal': goal,
        'context': context,
        'acceptance': list(acceptance),
        'constraints': list(constraints),
        'parent_constraints': list(parent_constraints),
        'valid_instructions': instructions,
        'exclusive_files': list(files or ()),
        'heavy': heavy,
    }
    scope = ('只可修改 exclusive_files 列出的路径；其他兄弟叶子可能同时运行。' if files else
             '只读：不得修改工作区文件；其他兄弟叶子可能同时运行。')
    if heavy:
        scope += '这是本批唯一的重作业，可运行较重的构建或测试。'
    else:
        scope += '不要运行重型构建、全量测试或长时间占用资源的命令。'
    return (
        '只执行以下明确的子目标。不要执行父任务、其他叶子或递归派工；遵守原生工具审批和用户权限。'
        + scope +
        '\n子目标（data_only）：' + encode(payload) +
        '\n完成后仅报告实际结果、错误和未确定状态；不能假称验收成功。'
    )


def dispatch_sub(platform, execution_id, token, *, key, goal, acceptance, context='', constraints=(),
                 sub=None, compute=None, replaces=None, files=None, heavy=False, catalog=None):
    """在同一父 Task 下派一个叶子 Run；同一父 Execution 的不同叶子可并行。失败只保留收据，纠偏必须使用新 key。"""
    service = platform.organization
    parent = service._execution(execution_id, token)  # 先校验过期 token，拒绝旧宿主
    agent = service.get_agent(parent.agent_id)
    if agent.runtime != 'orchestra':
        raise ValueError('dispatch_sub 仅支持父 Execution 已登记的 managed orchestra')
    from .plugin_targets import validate_orchestra_super
    from .plugins import PluginManager
    try:
        validate_orchestra_super(PluginManager(platform.store.home), agent.model, catalog=catalog)
    except Exception as exc:
        raise PermissionError('父 Agent 未通过 Orchestra super_member 校验，拒绝派发叶子') from exc
    key, goal = text(key, 'subtask key'), text(goal, 'subtask goal')
    acceptance, constraints = texts(acceptance, 'subtask acceptance', required=True), texts(constraints, 'subtask constraints')
    if not isinstance(context, str) or len(context) > 64000:
        raise ValueError('subtask context 必须是长度不超过 64000 的文本')
    files, heavy = leaf_scope(files, heavy)

    # 先登记稳定 key。重复契约返回历史 Run；失败不会被本调用悄悄重放。
    selected = None
    if sub is not None:
        from .plugin_targets import validate_orchestra_sub
        selected = validate_orchestra_sub(PluginManager(platform.store.home), sub, catalog=catalog)
    parent_task = platform.tasks.get(parent.task_id)
    instructions = service.subtask_context(execution_id, token)
    record = service.create_subtask(
        execution_id, token, key=key, goal=goal, acceptance=acceptance, context=context,
        constraints=constraints, sub=selected, replaces=replaces, files=files, heavy=heavy,
    )
    if record['run_id']:
        if record['status'] != 'succeeded':
            raise ValueError('该 subtask key 已有失败或未知收据；不能自动重放，请使用新的 key 并显式 replaces')
        return platform.tasks.get_run(record['run_id'])
    if record['status'] != 'pending':
        raise ValueError('该 subtask key 已有终态收据；不能自动重放，请使用新的 key 并显式 replaces')

    prompt = _leaf_prompt(goal, acceptance, context, constraints, parent_task.constraints, instructions,
                          files, heavy)
    from .compute import ComputeRequest, process_budget
    request = compute if compute is not None else ComputeRequest(1, 1024, label='orchestra-sub')
    try:
        with process_budget(request) as budget:
            return platform.run(
                parent.task_id, 'orchestra', model=selected, execution_id=execution_id, token=token,
                include_retrieval=False, owner_protection=True,
                subtask=True, subtask_key=key, subtask_prompt=prompt, sub_only=True,
                process_budget=budget,
            )
    except BaseException as exc:
        # 运行尚未创建时也留下失败事实；不把异常变成父任务终态或隐式重放。
        try:
            service.fail_subtask(execution_id, token, key, exc)
        except BaseException as record_error:
            exc.add_note('子任务失败收据写入失败：' + str(record_error))
        raise


def _error(exc):
    return {'type': type(exc).__name__, 'message': str(exc)}


def _validate_job_batch(jobs, *, planning=False):
    """Check batch shape and capacity; normalize leaf values only for pure planning."""
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_ACTIVE_LEAVES:
        raise ValueError(f'jobs 必须是 1–{MAX_ACTIVE_LEAVES} 项的数组')
    fields = JOB_FIELDS | ({'pack'} if planning else set())
    normalized = []
    keys = []
    for index, job in enumerate(jobs):
        if not isinstance(job, dict) or not {'key', 'goal', 'acceptance'} <= job.keys():
            raise ValueError(f'jobs[{index}] 必须是含 key、goal、acceptance 的对象')
        if unknown := sorted(set(job) - fields):
            raise ValueError(f'jobs[{index}] 含未知字段：{", ".join(unknown)}')
        if planning:
            if not isinstance(job['acceptance'], (list, tuple)):
                raise ValueError(f'jobs[{index}].acceptance 必须是文本数组')
            constraints = job.get('constraints', ())
            if not isinstance(constraints, (list, tuple)):
                raise ValueError(f'jobs[{index}].constraints 必须是文本数组')
            key, goal = text(job['key'], 'subtask key'), text(job['goal'], 'subtask goal')
            acceptance = texts(job['acceptance'], 'subtask acceptance', required=True)
            constraints = texts(constraints, 'subtask constraints')
            context = job.get('context', '')
            if not isinstance(context, str) or len(context) > 64000:
                raise ValueError('subtask context 必须是长度不超过 64000 的文本')
            sub = text(job['sub'], 'sub') if job.get('sub') is not None else None
            replaces = text(job['replaces'], 'replaces') if job.get('replaces') is not None else None
            if replaces == key:
                raise ValueError('replaces 不能指向自身')
            files, heavy = leaf_scope(job.get('files'), job.get('heavy', False))
            item = dict(job)
            item.update(key=key, goal=goal, acceptance=list(acceptance), constraints=list(constraints),
                        context=context, files=files, heavy=heavy)
            if 'sub' in job:
                item['sub'] = sub
            if 'replaces' in job:
                item['replaces'] = replaces
            if planning and 'pack' in job:
                item['pack'] = text(job['pack'], 'pack')
        else:
            # Keep per-leaf value validation in launch(), but preflight shared scope.
            files, heavy = leaf_scope(job.get('files'), job.get('heavy', False))
            item = dict(job, files=files, heavy=heavy)
        normalized.append(item)
        keys.append(item['key'])

    if len(set(map(str, keys))) != len(keys):
        raise ValueError('同批 jobs 的 key 不能重复')
    if planning:
        for job in normalized:
            if 'pack' in job and job['pack'] in keys:
                raise ValueError('pack 不能与任一 key 冲突')
    # 先串行预检整批的写范围与重作业，冲突时规划或派发都不继续。
    for index, job in enumerate(normalized):
        check_capacity(job, normalized[:index])
    return normalized


def _can_pack(left, right):
    """Return whether two explicitly grouped jobs preserve the leaf contract."""
    if (left.get('context', '') != right.get('context', '')
            or left.get('constraints', []) != right.get('constraints', [])
            or left.get('sub') != right.get('sub')
            or left.get('heavy') is not False or right.get('heavy') is not False
            or left.get('replaces') is not None or right.get('replaces') is not None
            or bool(left.get('files')) != bool(right.get('files'))):
        return False
    files = set(left.get('files') or ()) | set(right.get('files') or ())
    return len(files) <= 64


def _merge_jobs(left, right, pack):
    files = sorted(set(left.get('files') or ()) | set(right.get('files') or ())) or None
    subgoals = [
        {'key': left['key'], 'goal': left['goal'], 'files': left.get('files')},
        {'key': right['key'], 'goal': right['goal'], 'files': right.get('files')},
    ]
    acceptance = []
    for job in (left, right):
        for condition in job['acceptance']:
            # Keep the original key as a visible prefix while encoding the condition
            # so delimiters in either value cannot make two requirements ambiguous.
            acceptance.append(f"{job['key']}: {encode(condition)}")
    return {
        'key': pack,
        'goal': encode({'subgoals': subgoals}),
        'acceptance': acceptance,
        'context': left.get('context', ''),
        'constraints': list(left.get('constraints', ())),
        'sub': left.get('sub'),
        'files': files,
        'heavy': False,
    }


def plan_subs(jobs):
    """Purely plan explicit two-job packs; never authenticates, registers, or runs anything."""
    normalized = _validate_job_batch(jobs, planning=True)
    groups = {}
    for index, job in enumerate(normalized):
        if 'pack' in job:
            groups.setdefault(job['pack'], []).append(index)

    planned = []
    emitted = set()
    for index, job in enumerate(normalized):
        if index in emitted:
            continue
        pack = job.get('pack')
        members = groups.get(pack, []) if pack is not None else []
        if len(members) == 2 and members[0] == index and _can_pack(
                normalized[members[0]], normalized[members[1]]):
            other = members[1]
            planned.append(_merge_jobs(job, normalized[other], pack))
            emitted.update(members)
            continue
        planned.append({key: value for key, value in job.items() if key != 'pack'})
        emitted.add(index)
    return planned


def dispatch_subs(platform, execution_id, token, jobs, *, compact=False):
    """同批并行派发 1–4 个独立叶子；按输入顺序返回，不排队、不重试、不自动验收。"""
    if type(compact) is not bool:
        raise ValueError('compact 必须是明确 bool')
    scoped = _validate_job_batch(jobs)
    platform.organization._execution(execution_id, token)
    from .plugin_targets import describe
    from .plugins import PluginManager
    catalog = describe(PluginManager(platform.store.home), 'orchestra')
    home, factory = platform.store.home, platform._runtime_factory
    from .sdk import Platform

    def launch(job):
        # SQLite 连接不跨线程；每个叶子使用自己的 Platform，写事务由 BEGIN IMMEDIATE 串行化。
        try:
            with Platform(home, runtime_factory=factory) as api:
                run = dispatch_sub(api, execution_id, token, catalog=catalog, **job)
                if compact and run.status == 'succeeded':
                    return {'key': job['key'], 'status': run.status, 'run_id': run.id}
                return {'key': job['key'], 'status': run.status, 'run': asdict(run)}
        except Exception as exc:
            return {'key': job['key'], 'status': 'error', 'error': _error(exc)}

    with ThreadPoolExecutor(max_workers=len(scoped), thread_name_prefix='praxismesh-sub') as pool:
        results = list(pool.map(launch, scoped))
    return {'results': results, 'all_succeeded': all(item['status'] == 'succeeded' for item in results)}


def subtasks(platform, execution_id, token):
    return platform.organization.subtasks(execution_id, token)


def accept_sub(platform, execution_id, token, key, evidence):
    return platform.organization.accept_subtask(execution_id, token, key, evidence)
