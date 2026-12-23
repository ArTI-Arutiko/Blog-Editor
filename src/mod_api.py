"""The EFT registration API. Only plain JSON descriptions cross the process boundary."""
import inspect
from mod_catalog import GROUPS, resolve

NATIVE = {
    'process': '处理文章', 'extract-base64': '提取 Base64 文件', 'migrate-images': '迁移文件',
    'data': '生成数据', 'publish': '发布', 'svg': '修复 SVG', 'quotes': '单引号转换工具', 'test': '运行原测试脚本',
}


def label(value):
    if (not isinstance(value, str) or not value.strip() or len(value) > 80
            or not value.isprintable() or '/' in value):
        raise ValueError(f'名称必须是 1 到 80 个可见字符，不能含斜杠：{value!r}')
    return value.strip()


def callback(fn):
    if not callable(fn) or inspect.iscoroutinefunction(fn) or inspect.isgeneratorfunction(fn):
        raise ValueError('步骤和钩子需要普通函数，例如 def run(ctx)')
    inspect.signature(fn).bind(object())
    return fn


class Task:
    def __init__(self, page, name, native=''):
        self.page = page
        self.path = '/'.join(filter(None, [page.category, page.name, label(name)]))
        self.native = native
        self.steps = {}

    def step(self, name, fn):
        name = label(name)
        if self.native or name in self.steps:
            raise ValueError(f'{self.path} 不能添加重复或内置步骤 {name}')
        self.steps[name] = callback(fn)
        return self

    def describe(self):
        if not self.steps and not self.native:
            raise ValueError(f'{self.path} 缺少执行步骤')
        if self.native and self.page.options:
            raise ValueError(f'{self.path} 使用内置配置，请将自定义选项放在独立页面')
        return dict(owner=self.page.api.owner, path=self.path, native=self.native,
                    steps=list(self.steps), options=list(self.page.options.values()))


class Page:
    def __init__(self, api, category, name=''):
        self.api, self.category, self.name = api, label(category), name
        self.options = {}

    def page(self, name):
        if self.name:
            raise ValueError('菜单最多支持大类和页面两层')
        return Page(self.api, self.category, label(name))

    def _option(self, title, kind, default, values=None):
        title = label(title)
        if title in self.options:
            raise ValueError(f'选项重复：{title}')
        self.options[title] = dict(name=title, kind=kind, default=default, values=values)
        return self

    def select(self, title, values, default=None):
        if (not isinstance(values, (list, tuple)) or not values
                or not all(isinstance(v, str) and v.strip() for v in values)
                or len(set(values)) != len(values)):
            raise ValueError('下拉选项应为不重复的非空字符串列表')
        if default is None:
            default = values[0]
        if default not in values:
            raise ValueError(f'{title} 的默认值不在选项内')
        return self._option(title, 'select', default, list(values))

    def text(self, title, default=''):
        return self._option(title, 'text', str(default))

    def directory(self, title, default=''):
        return self._option(title, 'directory', str(default))

    def checkbox(self, title, default=False):
        return self._option(title, 'checkbox', bool(default))

    def task(self, name):
        return self.api.add(Task(self, name))

    def add_task(self, name, fn):
        return self.task(name).step(name, fn)

    def native(self, action):
        if action not in NATIVE:
            raise ValueError(f'未知内置操作 {action}')
        self.api.add(Task(self, NATIVE[action], action))
        return self


class Hooks:
    def __init__(self):
        self.functions = []

    def _add(self, mode, path, fn):
        if not isinstance(path, str) or not path.strip():
            raise ValueError('请指定操作的完整路径')
        self.functions.append((mode, path, callback(fn)))

    def before(self, path, fn):
        self._add('before', path, fn)

    def after(self, path, fn):
        self._add('after', path, fn)

    def replace(self, path, fn):
        self._add('replace', path, fn)


class Registration:
    def __init__(self, owner):
        self.owner = owner
        self.tasks = {}
        self.hooks = Hooks()

    def category(self, name):
        return Page(self, name)

    def add(self, task):
        if task.path in self.tasks:
            raise ValueError(f'重复操作 {task.path}')
        self.tasks[task.path] = task
        return task

    def describe(self):
        if not self.tasks and not self.hooks.functions:
            raise ValueError('register(editor) 没有注册任何操作或钩子')
        return dict(tasks=[task.describe() for task in self.tasks.values()],
                    hooks=[dict(owner=self.owner, mode=mode, path=path)
                           for mode, path, fn in self.hooks.functions])


def check_hooks(tasks, hooks, requires):
    """A hook may target its own task or a task owned by a direct dependency."""
    replacements = {}
    for hook in hooks:
        path, owner = hook['path'], hook['owner']
        if path not in tasks:
            raise ValueError(f'{owner} 找不到钩子目标 {path}')
        target = tasks[path]['owner']
        if owner != target and target not in requires.get(owner, ()):
            raise ValueError(f'{owner} 的 {hook["mode"]} 钩子指向 {target} 的操作「{path}」，'
                             f'请在 {owner} 的 manifest.json 中将 {target} 声明为直接依赖')
        if hook['mode'] == 'replace':
            if path in replacements:
                raise ValueError(f'替换冲突 {path}：{replacements[path]} 与 {owner}')
            replacements[path] = owner


def combine(descriptions, requires=None):
    """Retain all providers. Only the selected ones enter the active catalog."""
    registry = {key: [] for key in GROUPS}
    for data in descriptions:
        for key in GROUPS:
            registry[key].extend(data.get(key, ()))
    if requires is None:
        requires = {item['owner']: {} for items in registry.values() for item in items}
    return resolve(registry, requires)


def menu(catalog, task_names):
    """Keep native task names compatible with the original engine and shortcuts."""
    result = {}
    for task in catalog['tasks']:
        parts = task['path'].split('/')
        page = parts[1] if len(parts) == 3 else None
        key = task_names[task['native']] if task['native'] else task['path']
        result.setdefault(parts[0], {}).setdefault(page, {})[key] = task
    return result


def hooks_for(catalog, task):
    return [hook for hook in catalog['hooks'] if hook['path'] == task['path']]


def uses_native(catalog, task):
    return bool(task['native']) and not any(h['mode'] == 'replace' for h in hooks_for(catalog, task))


def stages(catalog, task, native_steps=()):
    hooks = hooks_for(catalog, task)
    def titles(mode, caption):
        return [f'{caption} · {h["owner"]}' for h in hooks if h['mode'] == mode]
    middle = titles('replace', '替换') or list(native_steps) or task['steps']
    return titles('before', '之前') + middle + titles('after', '之后')
