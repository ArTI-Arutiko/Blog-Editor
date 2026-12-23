"""Public declarations for .emd and .edc, evaluated only in the mod worker."""

from pathlib import Path
import re

from mod_api import callback, label
from mod_catalog import key_for


IMPORTS = {'classify', 'image.directory', 'file.directory', 'image.name', 'file.name',
           'image.markup', 'file.markup', 'link.markup', 'image.resolve', 'file.resolve'}


def _command(name):
    if not isinstance(name, str) or not re.fullmatch(r'[\w-]{1,40}', name):
        raise ValueError('指令名称为 1~40 个文字、数字、下划线或连字符，省略开头的斜杠')
    return name.casefold()


class _Templates:
    def __init__(self, add):
        self._add = add

    def add(self, name, text):
        if not isinstance(text, str):
            raise ValueError('模板内容必须是字符串')
        self._add('template', _command(name), '模板', value=text)


class _Actions:
    def __init__(self, add, kind):
        self._add, self.kind = add, kind

    def add(self, name, title, fn):
        if self.kind == 'command':
            name = _command(name)
        elif not isinstance(name, str) or not re.fullmatch(r'[\w.-]{1,80}', name):
            raise ValueError('按钮 ID 为 1~80 个文字、数字、点、下划线或连字符')
        self._add(self.kind, name, label(title), fn=callback(fn))


class _Imports:
    def __init__(self, add):
        self._add = add

    def override(self, name, fn):
        if name not in IMPORTS:
            raise ValueError(f'未知的导入功能 {name}')
        self._add('import', name, name, fn=callback(fn))


class _Provider:
    def __init__(self, add, kind):
        self._add, self.kind = add, kind

    def register(self, name, fn=None, *, render=None):
        if render is not None and fn is not None:
            raise ValueError(f'{self.kind} 只接受一个回调')
        self._add(self.kind, label(name), label(name), fn=callback(fn if fn is not None else render))


class _Events:
    def __init__(self, add):
        self._add = add

    def _on(self, event, fn):
        self._add('event', event, event, fn=callback(fn))

    def before_save(self, fn):
        self._on('before_save', fn)

    def after_save(self, fn):
        self._on('after_save', fn)

    def on_open(self, fn):
        self._on('on_open', fn)

    def on_new(self, fn):
        self._on('on_new', fn)

    def before_close(self, fn):
        self._on('before_close', fn)


class _Style:
    def __init__(self, add):
        self._add = add

    def set(self, name, value):
        from decoration import validate
        self._add('style', name, name, value=validate(name, value))


class ExtensionRegistration:
    def __init__(self, owner, folder):
        self.owner = owner
        self.folder = folder
        suffix = folder.suffix.lower()
        self.items = {}
        self.functions = {}
        if suffix == '.edc':
            self.style = _Style(self._add)
        elif suffix == '.emd':
            self.templates = _Templates(self._add)
            self.commands = _Actions(self._add, 'command')
            self.buttons = _Actions(self._add, 'button')
            self.imports = _Imports(self._add)
            self.frontmatter = _Provider(self._add, 'frontmatter')
            self.preview = _Provider(self._add, 'preview')
            self.markdown = _Provider(self._add, 'markdown')
            self.events = _Events(self._add)
        else:
            raise ValueError(f'未知模组类型 {suffix}')

    def _add(self, kind, name, title, *, value=None, fn=None):
        item = dict(kind=kind, owner=self.owner, name=name, label=title, value=value)
        key = key_for(item)
        if key in self.items:
            raise ValueError(f'{self.owner} 重复注册 {key}')
        self.items[key] = item
        if fn is not None:
            self.functions[key] = fn

    def describe(self):
        if not self.items:
            raise ValueError('register() 没有注册任何编辑器功能或样式')
        return dict(tasks=[], hooks=[], extensions=list(self.items.values()))


class ExtensionContext:
    """Callbacks receive serializable data, never a reference to the Tk application."""

    def __init__(self, channel, folder, payload):
        self._channel = channel
        self._folder = folder
        self._insertions = []
        self.number = 1
        for key, value in payload.items():
            if key.startswith('_') or hasattr(type(self), key):
                raise ValueError(f'上下文字段冲突 {key}')
            if key in ('project', 'articles', 'path', 'file') and value is not None:
                value = Path(value)
            setattr(self, key, value)

    def default(self):
        return {'use_default': True}

    def ask(self, prompt):
        return self._channel.request('ask', str(prompt))

    def next_number(self):
        return self.number

    def insert(self, text):
        if not isinstance(text, str):
            raise TypeError('ctx.insert 需要文本')
        self._insertions.append(text)

    def render_template(self, name, **values):
        root = self._folder.resolve()
        path = root / name
        if (Path(name).anchor or path.resolve() != path or not path.is_relative_to(root)
                or not path.is_file() or path.suffix.casefold() not in ('.html', '.htm')):
            raise ValueError('预览模板必须为当前模组中的相对 HTML 文件')
        return {'template': str(path), 'values': values}

    def invoke(self, fn):
        result = fn(self)
        if not self._insertions:
            return result
        if result is not None:
            raise ValueError('调用 ctx.insert 后请勿再返回其他结果')
        return ''.join(self._insertions)
