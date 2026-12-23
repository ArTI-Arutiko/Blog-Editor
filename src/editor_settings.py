"""Portable GUI preferences. Project paths are based on the executable, never cwd."""
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

DEFAULT_APP_NAME = 'Editor'
WRITING_DEFAULTS = {
    'frontmatter_mode': 'auto', 'preview_mode': 'default', 'preview_template': '',
    'preview_scripts': False, 'preview_live': True, 'preview_sync': True,
    'preview_keep_position': True,
}


def display_name(value):
    """Use a single printable line for both native and preview window titles."""
    name = value.strip() if isinstance(value, str) else ''
    return name if name and name.isprintable() else DEFAULT_APP_NAME


def resolve_path(value, base):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        return None
    try:
        path = Path(value.strip()).expanduser()
        if path.is_absolute():
            return path.resolve()
        if path.anchor or not base:  # Reject ambiguous drive-relative paths on Windows.
            return None
        return (base / path).resolve()
    except (ValueError, RuntimeError, OSError):
        return None


def valid_project(root):
    try:
        return root is not None and root.is_dir() and root.resolve() == root
    except (OSError, ValueError, RuntimeError):
        return False


def article_root(project, value=''):
    """Resolve a portable article directory without falling back from a bad explicit choice."""
    if not valid_project(project):
        raise ValueError('请选择一个有效的项目根目录。')
    if not value:
        for name in ('src/content', 'src/pages', 'pages'):
            if valid_project(project / name):
                return project / name
        return project
    root = resolve_path(str(value), project)
    if not valid_project(root) or not root.is_relative_to(project):
        raise ValueError('请在项目根目录内选择一个已有的文章目录，也可以选择项目根目录本身。')
    return root


def source_for_project(value, old, new, previous_source):
    """Follow a moved blog's internal input folder, leaving external inputs alone."""
    source = resolve_path(value, new)
    if (source and old and new and old != new and source == previous_source
            and source.is_relative_to(old) and not (new.is_relative_to(old) and source.is_relative_to(new))):
        return new / source.relative_to(old)
    return source


def read_object(raw):
    data = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('配置文件最外层需要是 JSON 对象')
    return data


class EditorSettings:
    def writing_for(self, project):
        """A project change must never authorize another project's template or script."""
        if not self.project or self.project == project:
            return {key: self.data.get(key, default) for key, default in WRITING_DEFAULTS.items()}
        profiles = self.data.get('writing_projects', {})
        if project and isinstance(profiles, dict):
            profile = profiles.get(self.paths(project, None)['project'])
            if profile is None:
                # Older projects may have been saved with absolute paths.
                profile = next((v for k, v in profiles.items() if resolve_path(k, self.home) == project), {})
            if isinstance(profile, dict):
                return {key: profile.get(key, default) for key, default in WRITING_DEFAULTS.items()}
        return WRITING_DEFAULTS.copy()

    def switch_writing(self, project):
        if project == self.project:
            return
        new = self.writing_for(project)
        profiles = self.data.get('writing_projects', {})
        profiles = profiles.copy() if isinstance(profiles, dict) else {}
        if self.project:
            profiles[self.data['project']] = self.writing_for(self.project)
        self.data.update(new, writing_projects=profiles, project=self.paths(project, None)['project'])

    @classmethod
    def local(cls):
        if getattr(sys, 'frozen', False):
            home = Path(sys.executable).resolve().parent
        else:
            home = Path(__file__).resolve().parent
            if home.name == 'src':
                home = home.parent
        legacy = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'ArTIEditor'
        return cls(home, legacy)

    def __init__(self, home=None, legacy=None):
        # Hidden test windows without an explicit settings directory use memory only.
        self.home = home.resolve() if home else None
        self.path = self.home / 'settings.json' if self.home else None
        self.problem = None
        self.original = None
        self.snapshot = None
        self.data = {}
        if self.path is None:
            return
        try:
            self.snapshot = self.path.read_bytes()
            self.data = read_object(self.snapshot)
            self.original = self.data.copy()
        except FileNotFoundError:
            if legacy:
                try:
                    self.data = read_object((legacy / 'settings.json').read_bytes())
                except (OSError, ValueError):
                    pass
                try:
                    self.data['shortcuts'] = read_object((legacy / 'shortcuts.json').read_bytes())
                except (OSError, ValueError):
                    pass
        except (OSError, ValueError) as error:
            self.problem = str(error)

    @property
    def app_name(self):
        return display_name(self.data.get('app_name'))

    @property
    def project(self):
        return resolve_path(self.data.get('project'), self.home)

    @property
    def source(self):
        return resolve_path(self.data.get('source'), self.project)

    @property
    def article_dir(self):
        value = self.data.get('article_dir')
        return value.strip() if isinstance(value, str) else ''

    def flag(self, name):
        value = self.data.get(name)
        return value if isinstance(value, bool) else True

    def paths(self, project, source):
        # Sibling folders can move as a pair. External projects stay absolute.
        location = project.as_posix()
        if self.original and self.project == project:
            # Keep manually chosen relative or absolute spellings across saves.
            location = self.data['project']
        elif self.home:
            if project.is_relative_to(self.home):
                location = project.relative_to(self.home).as_posix()
            elif project.parent == self.home.parent and project.name:
                location = '../' + project.name
            elif project == self.home.parent:
                location = '..'
        if source and source.is_relative_to(project):
            source = source.relative_to(project)
        return {'project': location, 'source': source.as_posix() if source else ''}

    def project_paths(self, project, articles):
        relative = article_root(project, articles).relative_to(project).as_posix()
        return {'project': self.paths(project, None)['project'], 'article_dir': relative}

    def save(self, **changes):
        updated = {**self.data, **changes}
        if 'task_settings' in changes:
            updated.pop('source', None)
            updated.pop('collection', None)
        if updated == self.original:
            return
        if self.path is not None:
            try:
                current = self.path.read_bytes()
            except FileNotFoundError:
                current = None
            if current != self.snapshot:
                raise ValueError('配置文件已在外部更改。请重启应用读取新配置。')
            if self.problem and current is not None:
                # A malformed file is never silently destroyed by a later save.
                with NamedTemporaryFile(dir=self.home, prefix='settings-invalid-',
                                        suffix='.json', delete=False) as backup:
                    backup.write(current)
                self.problem = None
            payload = (json.dumps(updated, indent=2, ensure_ascii=False) + '\n').encode('utf8')
            temp = NamedTemporaryFile(dir=self.home, prefix='settings-', suffix='.tmp',
                                     mode='wb', delete=False)
            try:
                with temp:
                    temp.write(payload)
                Path(temp.name).replace(self.path)
                self.snapshot = payload
            finally:
                Path(temp.name).unlink(missing_ok=True)
        self.data = updated
        self.original = updated.copy()
