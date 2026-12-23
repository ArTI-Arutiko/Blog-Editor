"""Run trusted Python mods outside the GUI process. This is fault isolation, not a sandbox."""
import contextlib
from datetime import date
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from mod_api import Registration, check_hooks, combine, hooks_for
from mod_catalog import GROUPS, key_for
from mod_extensions import ExtensionContext, ExtensionRegistration
from mod_store import ENTRIES, dependencies, verify
from engine.core import Cancelled


def register_all(folders, owners=None):
    registrations, requires = {}, {}
    for index, folder in enumerate(folders):
        meta = verify(folder)
        owner = meta['id']
        if owners is not None and owner not in owners:
            continue
        requires[owner] = dependencies(meta)
        # Import each entry as a separate package. Relative imports never
        # collide with a second mod's helpers of the same name.
        suffix = folder.suffix.lower()
        entry = ENTRIES[suffix]
        name = f'_editor_{suffix[1:]}_{index}'
        try:
            spec = importlib.util.spec_from_file_location(name, folder / entry,
                                                         submodule_search_locations=[str(folder)])
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            api = Registration(owner) if suffix == '.eft' else ExtensionRegistration(owner, folder)
            module.register(api)
            registrations[owner] = api
            api.describe()
        except BaseException as exc:
            raise ValueError(f'{owner} ({folder.name}/{entry}) 注册失败：{exc}') from exc
    return registrations, requires


def _json_value(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f'模组通信不能序列化 {type(value).__name__}')


class Channel:
    def __init__(self, root, stream):
        self.root, self.stream = root, stream
        self.offset = 0

    def send(self, kind, value=None):
        self.stream.write(json.dumps([kind, value], ensure_ascii=False, default=_json_value, allow_nan=False) + '\n')
        self.stream.flush()

    def request(self, kind, value=None):
        self.send(kind, value)
        response = self.root / 'answers.jsonl'
        while True:
            if not self.root.exists():
                raise Cancelled()
            if response.exists():
                with response.open('rb') as stream:
                    stream.seek(self.offset)
                    line = stream.readline()
                if line.endswith(b'\n'):
                    self.offset += len(line)
                    return json.loads(line)
            time.sleep(.03)


class TaskContext:
    def __init__(self, channel, request):
        self._channel = channel
        self.project = Path(request['project'])
        self.articles = Path(request['articles'])
        self.options = request['options']
        self.state = {}

    def log(self, message):
        self._channel.send('log', str(message))

    def ask(self, message):
        return self._channel.request('ask', str(message))

    def select_folder(self, message='请选择目录'):
        answer = self._channel.request('directory', str(message))
        return (self.project / answer).resolve() if answer else None

    def write(self, path, text):
        """Use the host's project checks and backup setting for text output."""
        if not isinstance(text, str):
            raise TypeError('ctx.write 仅支持文本')
        self._channel.request('write', [str(path), text])


def _registered(folders, catalog, owners):
    """Compare the complete registration, including any disabled alternatives."""
    registered, requires = register_all(folders, owners)
    registry = catalog.get('registry', catalog)
    if owners != registered.keys():
        raise ValueError('已安装的模组发生变化，请重新选择功能')
    for mid, api in registered.items():
        actual = api.describe()
        for key in GROUPS:
            if actual.get(key, []) != [item for item in registry.get(key, ()) if item['owner'] == mid]:
                raise ValueError(f'{mid} 本次注册与安装时的菜单不同，请检查脚本后重新加载 Mods')
    return registered, requires


def execute_extension(channel, request, folders):
    item, catalog = request['extension'], request['catalog']
    if item not in catalog.get('extensions', ()):
        raise ValueError('此模组功能未启用')
    owner = item['owner']
    registered, _ = _registered(folders, catalog, {owner})
    api = registered[owner]
    if item['kind'] in ('template', 'style'):
        return item['value']
    ctx = ExtensionContext(channel, api.folder, request['payload'])
    return ctx.invoke(api.functions[key_for(item)])


def execute(channel, request, folders):
    task, catalog = request['task'], request['catalog']
    if task not in catalog['tasks']:
        raise ValueError('此模组操作未启用')
    hooks = hooks_for(catalog, task)
    owners = {task['owner'], *(h['owner'] for h in hooks)}
    registered, requires = _registered(folders, catalog, owners)
    # A participating mod may also target tasks outside this run. Resolve those
    # owners from the installed catalog without importing unrelated scripts.
    check_hooks({item['path']: item for item in catalog['tasks']},
                (hook for hook in catalog['hooks'] if hook['owner'] in owners), requires)
    ctx = TaskContext(channel, request)
    path = task['path']

    def invoke(mode, caption):
        # Only the selected replacement may run, even if its alternatives also
        # own the current task, or supply a separate before/after hook.
        for owner in dict.fromkeys(h['owner'] for h in hooks if h['mode'] == mode):
            api = registered[owner]
            for kind, target, fn in api.hooks.functions:
                if kind == mode and path == target:
                    channel.send('stage', f'{caption} · {owner}')
                    fn(ctx)

    invoke('before', '之前')
    if any(h['mode'] == 'replace' for h in hooks):
        invoke('replace', '替换')
    elif task['native']:
        channel.request('native')
    else:
        for name, fn in registered[task['owner']].tasks[path].steps.items():
            channel.send('stage', name)
            fn(ctx)
    invoke('after', '之后')


def main(folder):
    sys.dont_write_bytecode = True
    root = Path(folder)
    request = json.loads((root / 'request.json').read_text('utf8'))
    folders = [Path(p) for p in request['folders']]
    # Windowed PyInstaller apps do not have stdout. Use a private UTF-8
    # event stream, keeping incidental prints out of the protocol.
    with (root / 'events.jsonl').open('w', encoding='utf8', newline='\n') as stream:
        channel = Channel(root, stream)
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                if 'extension' in request:
                    result = execute_extension(channel, request, folders)
                elif 'task' not in request:
                    mods, requires = register_all(folders)
                    descriptions = [api.describe() for api in mods.values()]
                    if request.get('declarations_only'):
                        # Hooks targeting existing packages need the combined registry.
                        # ModStore validates those links before activating the snapshot.
                        result = {key: [item for data in descriptions for item in data.get(key, ())]
                                  for key in GROUPS}
                    else:
                        result = combine(descriptions, requires)
                else:
                    execute(channel, request, folders)
                    result = None
            channel.send('done', result)
        except BaseException:
            channel.send('error', traceback.format_exc()[-2400:])


@contextlib.contextmanager
def worker_directory():
    temp = tempfile.TemporaryDirectory(prefix='editor-eft-')
    try:
        yield temp.name
    finally:
        try:
            temp.cleanup()
        except PermissionError as error:
            # Windows may briefly hold the worker's current directory after exit.
            if getattr(error, 'winerror', None) != 32:
                raise
            time.sleep(.1)
            temp.cleanup()


def worker(folders, payload, *, context=None, native=None, timeout=30, executable=None):
    with worker_directory() as temp:
        root = Path(temp)
        request = dict(payload, folders=[str(p.resolve()) for p in folders])
        (root / 'request.json').write_text(json.dumps(request, default=_json_value, allow_nan=False), encoding='utf8')
        if executable or getattr(sys, 'frozen', False):
            cmd = [str(executable or sys.executable), '--mod-worker', temp]
        else:
            cmd = [sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()), temp]
        proc = subprocess.Popen(cmd, cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            return receive(proc, root, context, native, timeout, extension='extension' in request)
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def receive(proc, root, ctx, native, timeout, *, extension=False):
    deadline = time.monotonic() + timeout if timeout else None
    events = root / 'events.jsonl'
    offset = 0
    native_called = False
    while True:
        if deadline and time.monotonic() >= deadline:
            raise ValueError('模组回调超时' if extension else '模组注册超时，请检查入口文件')
        if ctx and hasattr(ctx, 'check'):
            ctx.check()
        exited = proc.poll() is not None
        if events.exists():
            with events.open('rb') as stream:
                stream.seek(offset)
                for line in stream:
                    if not line.endswith(b'\n'):
                        break
                    offset += len(line)
                    kind, data = json.loads(line)
                    if kind == 'error':
                        raise ValueError(data)
                    if kind == 'done':
                        if proc.wait(timeout=5):
                            raise ValueError('模组进程异常退出')
                        return data
                    if extension and (ctx is None or kind != 'ask'):
                        raise ValueError('此编辑操作不支持交互式请求')
                    if ctx is None:
                        raise ValueError('注册阶段不得调用处理操作')
                    if hasattr(ctx, 'check'):
                        ctx.check()
                    if kind in ('stage', 'log'):
                        ctx.log('阶段' if kind == 'stage' else '模组', data)
                        continue
                    if kind == 'native' and native and not native_called:
                        native_called = True
                        answer = native()
                    elif kind == 'ask':
                        started = time.monotonic()
                        answer = ctx.ask(data)
                        if deadline:
                            deadline += time.monotonic() - started
                    elif kind == 'directory':
                        chosen = ctx.ask_directory(data, ctx.project)
                        answer = str(chosen) if chosen else ''
                    elif kind == 'write':
                        target = (ctx.project / data[0]).resolve()
                        if not target.is_relative_to(ctx.project):
                            raise ValueError('模组写入路径超出项目')
                        answer = ctx.write(target, data[1])
                    else:
                        raise ValueError(f'无效的模组指令 {kind}')
                    with (root / 'answers.jsonl').open('ab') as reply:
                        reply.write(json.dumps(answer).encode('utf8') + b'\n')
        if exited:
            raise ValueError(f'模组进程提前退出，退出码 {proc.returncode}')
        time.sleep(.025)


def trial(folders, *, declarations_only=False):
    return worker(folders, dict(declarations_only=declarations_only))


def run_mod(folders, catalog, task, ctx, options, native=None):
    worker(folders, dict(catalog=catalog, task=task, project=str(ctx.project), articles=str(ctx.articles),
                         options=options), context=ctx, native=native, timeout=None)


def run_extension(folders, catalog, item, payload, context=None):
    """Execute only the active editor callback in a disposable worker."""
    return worker(folders, dict(catalog=catalog, extension=item, payload=payload), context=context)


if __name__ == '__main__':
    main(sys.argv[1])
