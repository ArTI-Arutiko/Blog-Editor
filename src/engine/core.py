import datetime as dt
import json
from pathlib import Path
import re
import threading
import yaml


class Cancelled(Exception):
    pass


class ArticlePrompt(str):
    pass


BACK = object()


class AttachmentPrompt(str):
    def __new__(cls, message, directory=None, *, files=(), titles=(), choices=(), candidate=None):
        prompt = super().__new__(cls, message)
        prompt.files = tuple(files)
        prompt.titles = tuple(titles)
        prompt.choices = tuple(choices)
        prompt.candidate = candidate
        prompt.directory = directory
        return prompt


class DirectoryPrompt(str):
    def __new__(cls, message, root):
        prompt = super().__new__(cls, message)
        prompt.root = Path(root).resolve()
        return prompt


def read(path):
    with Path(path).open(encoding='utf-8', newline='') as file:
        return file.read()


def split_document(text):
    match = re.match(r'\A(?:\ufeff)?---\r?\n(.*?)\r?\n---(?:\r?\n|$)', text, re.S)
    if not match:
        return {}, '', text
    data = yaml.safe_load(match[1]) or {}
    if not isinstance(data, dict):
        raise ValueError('frontmatter 必须是 YAML 对象')
    return data, match[0], text[match.end():]


def split_markdown(text):
    """In plain Markdown, dashed rules may frame prose instead of YAML."""
    empty = re.match(r'\A\ufeff?---\r?\n---(?:\r?\n|$)', text)
    if empty:
        return {}, empty[0], text[empty.end():]
    try:
        return split_document(text)
    except (ValueError, yaml.YAMLError):
        return {}, '', text


def markdown_files(directory):
    directory = Path(directory)
    if not directory.exists():
        return []
    result = []
    for child in sorted(directory.iterdir(), key=lambda p: p.name.casefold()):
        if child.name.startswith('_') or child.is_symlink() or child.is_junction():
            continue
        if child.is_dir():
            result.extend(markdown_files(child))
        elif child.suffix.lower() == '.md':
            result.append(child)
    return result


def normalized_path(value):
    return re.sub(r'\.md$', '', value.replace('\\', '/'), flags=re.I).replace('.', '').replace(' ', '-').lower()


def contained_path(root, value):
    root = Path(root).resolve()
    target = (root / value.strip().strip('"').replace('\\', '/')).resolve()
    if not target.is_relative_to(root):
        raise ValueError('路径不能超出 ' + str(root))
    return target


def json_default(value):
    if isinstance(value, (dt.date, dt.datetime)):
        return value.strftime('%Y-%m-%dT00:00:00.000Z')
    raise TypeError(type(value).__name__)


class Context:
    def __init__(self, project, log, ask, cancelled=None, backup=True, source=None, collection='CTF', stage=None,
                 *, articles=None, use_prepare=True):
        self.project = Path(project).resolve()
        self.articles = self.project / (articles if articles is not None else 'src/content')
        if not self.articles.is_relative_to(self.project) or self.articles.resolve() != self.articles:
            raise ValueError('文章目录必须位于项目内')
        self.source = Path(source if source is not None else project).resolve()
        self.prepare = (self.source / '_Prepare').resolve() if use_prepare else self.project / '_Prepare'
        if not self.prepare.is_relative_to(self.source):
            raise ValueError('_Prepare 不能通过符号链接指向所选目录之外')
        if collection not in ('CTF', 'DF'):
            raise ValueError('处理规则必须是 CTF 或 DF')
        self.collection = collection
        self.output = log
        self.input = ask
        self.cancelled = cancelled or threading.Event()
        self.backup = backup
        self.backup_root = self.project / '_editor_backups' / dt.datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        self.saved = set()
        self.asset_dirs = {}
        self.errors = 0
        self._stage_started = False
        self.stage = stage

    def collection_root(self, collection):
        directory = self.articles / collection
        if not directory.is_relative_to(self.articles) or directory.resolve() != directory:
            raise ValueError('集合目录不能超出文章目录或通过链接重定向')
        return directory

    def check(self):
        if self.cancelled.is_set():
            raise Cancelled('操作已停止；已写入的文件可从备份恢复。')

    def log(self, kind, message):
        if kind == '阶段':
            if self.stage:
                self.stage(message, self.errors)
            if self._stage_started:
                self.output('\n\n')
            self._stage_started = True
        self.output(f'[{dt.datetime.now():%H:%M:%S}] [{kind}] {message}\n')

    def ask(self, message):
        self.check()
        self.log('输入', message)
        answer = self.input(message)
        self.check()
        if isinstance(message, AttachmentPrompt):
            if answer is BACK:
                self.log('回溯', '已撤回上一次选择')
                return BACK
            return answer.strip()
        self.log('回答', answer or '（留空）')
        return answer.strip()

    def ask_directory(self, message, root):
        while True:
            answer = self.ask(DirectoryPrompt(message, root))
            if not answer:
                return None
            try:
                directory = contained_path(root, answer)
                if directory.exists() and not directory.is_dir():
                    raise ValueError('请选择文件夹，而不是文件')
                return directory
            except (ValueError, OSError) as error:
                self.log('提示', f'{error}；请重新拖入文件夹或输入路径。')

    def write(self, path, value):
        self.check()
        path = Path(path).resolve()
        if not path.is_relative_to(self.project) and not path.is_relative_to(self.prepare):
            raise ValueError('拒绝写入博客输出目录或输入 _Prepare 之外的文件')
        binary = isinstance(value, bytes)
        old = path.read_bytes() if path.exists() else None
        new = value if binary else value.encode('utf-8')
        if old == new:
            self.log('跳过', self.display_path(path) + '：未变化')
            return
        if self.backup and old is not None and path not in self.saved:
            relative = path.relative_to(self.project) if path.is_relative_to(self.project) else Path('_input') / path.relative_to(self.prepare)
            destination = self.backup_root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(old)
            self.saved.add(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # 同目录临时文件再替换，避免写到一半留下残缺文件。
        import tempfile
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='._editor_', delete=False) as file:
                temporary = Path(file.name)
                file.write(new)
            temporary.replace(path)
        finally:
            if temporary and temporary.exists():
                temporary.unlink()
        self.log('成功', self.display_path(path))

    def display_path(self, path):
        path = Path(path).resolve()
        if path.is_relative_to(self.prepare):
            return str(Path('_Prepare') / path.relative_to(self.prepare))
        return str(path.relative_to(self.project)) if path.is_relative_to(self.project) else str(path)

    def write_json(self, path, value):
        self.write(path, json.dumps(value, ensure_ascii=False, indent=4, default=json_default))

    def each(self, files, operation):
        self.log('信息', f'共 {len(files)} 个文件')
        for index, file in enumerate(files, 1):
            self.check()
            self.log('文件', f'{index}/{len(files)} · {self.display_path(file)}')
            try:
                operation(file)
            except Cancelled:
                raise
            except Exception as error:
                self.errors += 1
                self.log('错误', f'{file.name}：{error}')
