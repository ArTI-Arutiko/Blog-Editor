"""Staged pictures and attachments. File numbers are reserved independently of undo."""
import filecmp
import html
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from tkinter import filedialog
from uuid import uuid4

from PIL import Image

from article_checks import (FILE, IMAGE, LINK, Reference, asset_dir, asset_path, project_asset,
                            references, relative_asset)
from engine.core import read, split_markdown
from frontmatter_form import metadata_mode, split_source


class AssetLookupError(ValueError):
    """An explicit resolver failed. Don't silently drop referenced staged files."""


class ImportCancelled(Exception):
    """The user closed a resource-folder picker."""


def _resource_name(name):
    if (not isinstance(name, str) or not name or name in ('.', '..') or name.endswith((' ', '.'))
            or Path(name).name != name or any(c in name for c in r'\/:*?"<>|')
            or not name.isprintable() or getattr(os.path, 'isreserved', lambda _: False)(name)):
        raise ValueError('资源文件名无效，请提供单个文件名')
    return name


class Pictures:
    def __init__(self, editor):
        self.editor = editor
        self.project = editor.document_context.project
        self.public = self.project / 'public'
        self.temp = tempfile.TemporaryDirectory(prefix='ArTI-images-')
        self.staged = {}
        self.downloads = {}
        self.directories = {}
        self.resolved = {}
        self._resolved_front = {}
        self._named_images = set()
        self.owned = set()

    @property
    def blog(self):
        return metadata_mode(self.editor) == 'blog'

    def _override(self, name, default, **kwargs):
        if not getattr(self.editor, 'mods', None):
            return default
        from writing_extensions import asset_override
        return asset_override(self.editor, name, default, **kwargs)

    def _has_override(self, *names):
        from writing_extensions import items
        return any(item['name'] in names for item in items(self.editor, 'import'))

    def auto_numbered(self, path):
        # Restored drafts may have only the file name and the active naming rule.
        return (path.stem.isdecimal() and path not in self._named_images
                and not self._has_override('image.name'))

    def _key(self, document):
        settings = self.editor.settings
        return (settings.data.get('project') or self.project.as_posix(),
                document.relative_to(self.project).as_posix())

    def remember(self, document):
        """Never store virtual draft paths or change the article's frontmatter."""
        if not self.directories or not hasattr(self.editor, 'settings'):
            return
        if document.is_relative_to(self.editor.document_context.articles / '_editor_drafts'):
            return
        settings = self.editor.settings
        project, path = self._key(document)
        projects = settings.data.get('asset_directories', {})
        if not isinstance(projects, dict) or not isinstance(projects.get(project, {}), dict):
            raise ValueError('资源目录配置格式无效')
        docs = projects.get(project, {})
        if not isinstance(docs.get(path, {}), dict):
            raise ValueError('文章资源配置格式无效')
        values = dict(docs.get(path, {}))
        values.update({key: p.relative_to(self.project).as_posix() for key, p in self.directories.items()})
        settings.save(asset_directories={**projects, project: {**docs, path: values}})

    def selected_directory(self, downloads=False):
        kind = 'file' if downloads else 'image'
        if kind in self.directories:
            return project_asset(self.project, self.directories[kind])
        if not hasattr(self.editor, 'settings'):
            return None
        project, path = self._key(self.editor.document_path)
        try:
            value = self.editor.settings.data.get('asset_directories', {}).get(project, {}).get(path, {}).get(kind)
        except AttributeError as exc:
            raise ValueError('资源目录配置格式无效') from exc
        if isinstance(value, str) and value:
            folder = project_asset(self.project, self.project / value)
            if folder.is_dir():
                self.directories[kind] = folder
                return folder
        return None

    def choose_directory(self, downloads=False):
        kind, caption = ('file', '附件') if downloads else ('image', '图片')
        initial = self.selected_directory(downloads) or self.editor.document_path.parent
        choice = filedialog.askdirectory(parent=self.editor, title=f'为本文选择{caption}保存目录（项目内）',
                                         initialdir=str(initial if initial.is_dir() else self.project),
                                         mustexist=True)
        if not choice:
            raise ImportCancelled()
        folder = project_asset(self.project, Path(choice))
        if not folder.is_dir():
            raise ValueError('请选择存在的资源目录')
        before = self.directories.copy()
        self.directories[kind] = folder
        try:
            self.remember(self.editor.document_path)
        except (ValueError, OSError):
            self.directories = before
            raise
        return folder

    def folder(self, downloads=False, source=None):
        kind = 'file' if downloads else 'image'
        default = None
        if self.blog:
            data = split_markdown(self.editor.document_front)[0]
            if not downloads:
                data['imageDir'] = self.editor.body_editor.image_dir
            if data.get('downloadDir' if downloads else 'imageDir'):
                default = asset_dir(self.project, data, FILE if downloads else IMAGE)
        else:
            default = self.selected_directory(downloads)
        chosen = self._override(kind + '.directory', str(default) if default else None,
                                file=source if isinstance(source, Path) else None)
        if chosen is None:
            if self.blog:
                field = 'downloadDir' if downloads else 'imageDir'
                raise ValueError('请先在文章信息中设置 ' + field)
            return self.choose_directory(downloads)
        if not isinstance(chosen, (str, Path)) or not str(chosen).strip():
            raise ValueError('模组需要返回有效的资源目录')
        folder = project_asset(self.project, self.project / chosen)
        if folder.exists() and not folder.is_dir():
            raise ValueError('请选择资源目录')
        return folder

    def resolve(self, src, downloads=False, *, document=None, data=None):
        """Map a local URL to the final path. The caller may substitute a staged copy."""
        url = urlsplit(src.strip())
        if url.scheme or url.netloc or not url.path:
            raise ValueError('资源地址无效')
        document = document or self.editor.document_path
        kind = 'file' if downloads else 'image'
        custom = self._has_override(kind + '.resolve')
        if custom and data is None:
            source = self.editor.document_front if document == self.editor.document_path else read(document)
            data = split_source(source, metadata_mode(self.editor))[0]
        if self.blog:
            if data is None:
                data = (split_markdown(self.editor.document_front)[0] if downloads else
                        {'imageDir': self.editor.body_editor.image_dir})
            target = asset_path(self.project, data, Reference(FILE if downloads else IMAGE, src, 0))
        else:
            target = relative_asset(self.project, document, src)
        if not custom:
            return target
        key = (document, kind, src, target)
        fields = repr(data)
        try:
            if key not in self.resolved or self._resolved_front.get(key) != fields:
                value = self._override(kind + '.resolve', str(target), filename=target.name, url=src,
                                       path=document, frontmatter=data)
                if not isinstance(value, (str, Path)) or not str(value).strip():
                    raise ValueError('无法解析资源地址')
                self.resolved[key] = project_asset(self.project, self.project / value)
                self._resolved_front[key] = fields
            return project_asset(self.project, self.resolved[key])
        except (ValueError, OSError) as error:
            raise AssetLookupError(f'{src} 解析失败，{error}') from error

    def markup(self, target, downloads=False):
        kind = 'file' if downloads else 'image'
        if self.blog:
            name = quote(target.name, safe='')
            text = (f'<a href="{name}" download>文件</a>' if downloads else
                    f'<img src="{name}" alt="" style="max-width: 80%; height: auto;" />')
        else:
            name = quote(Path(os.path.relpath(target, self.editor.document_path.parent)).as_posix(), safe='/')
            label = re.sub(r'([\\\[\]])', r'\\\1', target.name)
            text = f'[{label}]({name})' if downloads else f'![]({name})'
        result = self._override(kind + '.markup', text, file=target, filename=target.name, url=name)
        if not isinstance(result, str) or not result.strip():
            raise ValueError('资源引用必须为非空的 Markdown 或 HTML')
        # The save/undo scanner must be able to find the same file. A custom
        # address without a matching resolver would otherwise create a dead link.
        from writing_extensions import items
        if any(i['name'].startswith(kind + '.') for i in items(self.editor, 'import')):
            source = self.editor.document_front + '\n' + result
            if target not in self.references(source, downloads=downloads):
                raise ValueError(f'资源地址未指向 {target.name}，请检查 {kind}.markup 和 {kind}.resolve')
        return result

    def add_download(self, source):
        folder = self.folder(True, source)
        name = self._override('file.name', source.name, file=source, filename=source.name)
        target = project_asset(self.project, folder / _resource_name(name))
        if target in self.staged or target == self.editor.document_path:
            raise ValueError('附件保存位置与已有资源冲突')
        previous = self.downloads.get(target, target)
        markup = self.markup(target, True)
        if previous.exists():
            if not previous.is_file() or not filecmp.cmp(source, previous, shallow=False):
                raise ValueError('同名附件内容不同，请先重命名：' + source.name)
        else:
            temporary = Path(self.temp.name) / uuid4().hex
            shutil.copyfile(source, temporary)
            self.downloads[target] = temporary
        return markup

    def counter(self, folder, reserve=False):
        import hashlib
        key = hashlib.sha256(str(folder).casefold().encode()).hexdigest()
        record = self.public.parent / '_editor_backups' / 'image-numbers' / key
        if record.resolve() != record:
            raise ValueError('图片编号记录路径异常')
        record.parent.mkdir(parents=True, exist_ok=True)
        previous = int(record.read_text()) if record.exists() else 0
        numbers = [int(p.stem) for p in folder.glob('*') if p.stem.isdecimal()]
        number = max([previous, *numbers]) + int(reserve)
        with tempfile.NamedTemporaryFile(dir=record.parent, delete=False) as out:
            temporary = Path(out.name)
            out.write(str(number).encode())
        try:
            temporary.replace(record)
        finally:
            temporary.unlink(missing_ok=True)
        return number

    def add(self, source):
        folder = self.folder(source=source)
        temporary = Path(self.temp.name) / uuid4().hex
        if isinstance(source, Path):
            shutil.copyfile(source, temporary)
            with Image.open(temporary) as image:
                image.verify()
            suffix = source.suffix.lower()
        else:
            source.save(temporary, format='PNG')
            suffix = '.png'
        default = str(self.counter(folder, True)) + suffix
        name = self._override('image.name', default, file=source if isinstance(source, Path) else None,
                              filename=default)
        target = project_asset(self.project, folder / _resource_name(name))
        if target in self.staged or target in self.downloads or target.exists():
            raise ValueError('图片文件名冲突：' + target.name)
        markup = self.markup(target)
        self.staged[target] = temporary
        if name != default or self._has_override('image.name'):
            self._named_images.add(target)
        return markup

    def references(self, text, *, downloads=False, document=None):
        data, _, body = split_source(text, metadata_mode(self.editor))
        kinds = ((FILE,) if self.blog else (FILE, LINK)) if downloads else (IMAGE,)
        paths = set()
        for ref in references(body):
            if ref.kind not in kinds:
                continue
            try:
                path = self.resolve(ref.url, downloads, document=document, data=data)
            except AssetLookupError:
                raise
            except (ValueError, OSError):
                continue
            paths.add(path)
        return paths

    def changes(self, updated):
        # A destination directory may have become a symlink after insertion.
        # Validate before scanning so a now-invalid URL cannot silently be skipped.
        for target in self.staged.keys() | self.downloads.keys():
            project_asset(self.project, target)
        wanted = self.references(updated)
        # A resolver can interpret any link as shared. Avoid a blocking call to
        # a mod for each reference in the entire project on the Tk main thread.
        if self._has_override('image.resolve', 'file.resolve'):
            return wanted, set()
        removed = self.references(self.editor.document_original) - wanted
        # A plain Markdown reference can name any file. Reclaim only pictures created
        # by this session that still have their exact original bytes.
        if self.blog:
            removed = {p for p in removed if p.is_relative_to(self.public / 'Picture')}
        else:
            removed = {p for p in removed & self.owned if p.is_file() and p in self.staged and
                       filecmp.cmp(p, self.staged[p], shallow=False)}
        return wanted, {p for p in removed if p.is_file()}

    def save(self, updated, changes=None):
        editor = self.editor
        wanted, removed = changes if changes is not None else self.changes(updated)
        if removed and self._has_override('image.resolve', 'file.resolve'):
            removed = set()
        if removed:
            # Keep alternate references and shared assets, including legacy full URLs.
            from article_checks import articles
            for article in articles(editor.document_context.articles, hidden=True, suffixes=('.md', '.mdx')):
                source = updated if article == editor.document_path else read(article)
                if not self.blog:
                    removed.difference_update(self.references(source, document=article))
                    removed.difference_update(self.references(source, document=article, downloads=True))
                    if not removed:
                        break
                    continue
                decoded = unquote(html.unescape(source)).casefold()
                for p in tuple(removed):
                    directory = p.parent.relative_to(self.public).as_posix().casefold()
                    if directory in decoded and re.search(r'(?<![\w.-])' + re.escape(p.name.casefold()) + r'(?![\w.-])', decoded):
                        removed.discard(p)
        pending = {path: self.staged[path] for path in wanted & self.staged.keys()}
        if self.downloads:
            refs = self.references(updated, downloads=True)
            pending.update({path: self.downloads[path] for path in refs & self.downloads.keys()})

        def commit():
            if read(editor.document_path) != editor.document_original:
                raise ValueError('文档已被其他程序修改')
            editor.document_context.write(editor.document_path, updated)

        self.commit_assets(pending, removed, commit)

    def commit_assets(self, pending, removed, commit):
        """Commit the document last. A failed save rolls back only our own files."""
        editor = self.editor
        created, moved = [], {}
        try:
            for path, source in pending.items():
                if project_asset(self.project, path) != path or path == editor.document_path:
                    raise ValueError('资源路径已变更：' + path.name)
                if path.exists():
                    if not path.is_file() or not filecmp.cmp(source, path, shallow=False):
                        raise ValueError('资源文件冲突：' + path.name)
                    continue
                path.parent.mkdir(parents=True,exist_ok=True)
                with source.open('rb') as src, path.open('xb') as out:
                    created.append(path)
                    shutil.copyfileobj(src,out)
            for path in removed:
                if project_asset(self.project, path) != path or path == editor.document_path:
                    raise ValueError('资源路径已变更：' + path.name)
                self.counter(path.parent)
                backup = editor.document_context.backup_root / 'images' / uuid4().hex / path.name
                backup.parent.mkdir(parents=True,exist_ok=True)
                path.rename(backup)
                moved[path] = backup
            commit()
        except Exception:
            for path, backup in moved.items():
                backup.rename(path)
            for path in created:
                path.unlink()
            raise
        self.owned.update(path for path in created if path in self.staged)
        self.staged.update(moved)
