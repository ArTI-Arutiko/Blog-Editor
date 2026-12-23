"""Manual mod discovery and installation.

No module in a user-provided directory is imported here. A caller runs the trial
in a separate process. This detects changes to files; it does not sandbox Python.
"""
from base64 import b64decode, b64encode
from graphlib import TopologicalSorter, CycleError
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
from tempfile import NamedTemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from packaging.specifiers import SpecifierSet
from packaging.version import Version
from mod_catalog import GROUPS, inherit, management, resolve


EDITOR_VERSION = '0.2.0'
API_VERSION = 1
_ID = re.compile(r'[a-z0-9][a-z0-9._-]{0,79}')
ENTRIES = {'.eft': 'format.py', '.emd': 'editor.py', '.edc': 'decoration.py'}
_METADATA = {'manifest.json', 'manifest.sig'}


class ModError(ValueError):
    """A validation or installation failure suitable for showing to the user."""


def _json(data):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ModError(f'JSON 字段重复：{k}')
            obj[k] = v
        return obj
    obj = json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ModError('JSON 顶层应为对象')
    return obj


def _dump(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf8')


def _write(path, raw):
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(tmp.name)
    try:
        with tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _hash(path):
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def _directory(path):
    """Reject links including junctions. Never resolve a supplied manifest path."""
    info = path.lstat()
    if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ModError(f'不允许目录联接或重解析点：{path}')
    if stat.S_ISDIR(info.st_mode):
        return True
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ModError(f'不允许链接或特殊文件：{path}')
    return False


def _children(folder):
    if not _directory(folder):
        raise ModError(f'需要目录：{folder}')
    seen = set()
    for item in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
        name = item.name
        if (name.casefold() in seen or name.endswith((' ', '.')) or '\\' in name
                or ':' in name or not name.isprintable()):
            raise ModError(f'文件名重复或不合规：{item}')
        seen.add(name.casefold())
        yield item, _directory(item)


def scan(mods):
    """Search arbitrary group folders, never recurse into any mod package."""
    def walk(folder):
        for item, directory in _children(folder):
            if not directory:
                continue
            suffix = item.suffix.casefold()
            if suffix in ENTRIES:
                yield item
            else:
                yield from walk(item)
    return list(walk(Path(mods))) if os.path.lexists(mods) else []


def _files(folder):
    for child, directory in _children(folder):
        if directory:
            yield from _files(child)
        else:
            yield child


def _inventory(folder):
    entry = ENTRIES.get(folder.suffix.lower())
    if not entry:
        raise ModError('需要 .eft、.emd 或 .edc 模组文件夹')
    files = {path.relative_to(folder).as_posix(): path for path in _files(folder)}
    for name in files:
        if name.lower() in _METADATA and name not in _METADATA:
            raise ModError(f'请使用小写文件名 {name.lower()}')
    if 'manifest.json' not in files or entry not in files:
        missing = 'manifest.json' if 'manifest.json' not in files else entry
        raise ModError(f'不合规的模组，缺少 {missing}')
    return files


def dependencies(meta):
    """Normalize the no-dependencies marker and version wildcards for PEP 440."""
    deps = meta.get('dependencies', '*')  # v1 manifests used to omit this field.
    if deps == '*':
        return {}
    if not isinstance(deps, dict):
        raise ModError('dependencies 应为 "*"（无依赖）或模组 ID 到版本约束的对象')
    result = {}
    for mid, spec in deps.items():
        if not isinstance(mid, str) or not _ID.fullmatch(mid):
            raise ModError(f'依赖模组 ID 无效：{mid}')
        if not isinstance(spec, str):
            raise ModError(f'{mid} 的依赖版本应为字符串')
        result[mid] = '' if spec == '*' else spec
        SpecifierSet(result[mid])
    return result


def _validate(meta):
    for name, expected in (('manifest_version', 1), ('api_version', API_VERSION)):
        if type(meta.get(name)) is not int or meta[name] != expected:
            raise ModError(f'当前仅支持 {name} = {expected}')
    if not _ID.fullmatch(meta.get('id', '')):
        raise ModError('id 需以小写英文字母或数字开头，仅允许 a-z、0-9、点、下划线和短横线，最多 80 个字符')
    authors = meta.get('author')
    if not isinstance(authors, list):
        authors = [authors]
    if not authors or not all(isinstance(s, str) and s.strip() and s.isprintable()
                              for s in [*authors, meta.get('name'), meta.get('version')]):
        raise ModError('请填写有效的 name、author 和 version')
    Version(meta['version'])
    if not isinstance(meta.get('editor_version', ''), str):
        raise ModError('editor_version 必须是版本约束字符串')
    if EDITOR_VERSION not in SpecifierSet(meta.get('editor_version', '')):
        raise ModError(f'需要 Editor {meta["editor_version"]}，本机为 {EDITOR_VERSION}')
    dependencies(meta)
    conflicts = meta.get('conflicts', [])
    if not isinstance(conflicts, list) or not all(isinstance(mid, str) and _ID.fullmatch(mid) for mid in conflicts):
        raise ModError('conflicts 应为模组 ID 数组')


def _fingerprint(public):
    return sha256(public).hexdigest()


def _signed_content(folder, raw):
    # Domain separation also protects packages containing more than one entry file.
    return b'Editor\0' + folder.suffix.lower().encode('ascii') + b'\0' + raw


def _verify(folder, *, rewrite=False, signing=False):
    try:
        files = _inventory(folder)
        raw = files['manifest.json'].read_bytes()
        meta = _json(raw)
        _validate(meta)
        hashes = {name: _hash(path) for name, path in files.items() if name not in _METADATA}
        integrity = {'algorithm': 'SHA256', 'files': hashes}
        if rewrite:
            if not dependencies(meta):
                meta['dependencies'] = '*'
            meta['integrity'] = integrity
            _write(files['manifest.json'], _dump(meta))
            return meta
        declared = meta.get('integrity')
        if not isinstance(declared, dict) or declared.get('algorithm') != 'SHA256':
            raise ModError('缺少 integrity 或哈希算法不是 SHA256')
        expected = declared.get('files')
        if not isinstance(expected, dict):
            raise ModError('integrity.files 必须是对象')
        # Compare the inventory without ever opening an untrusted relative path.
        for name in sorted(set(hashes) | set(expected)):
            if name not in hashes or hashes[name] != expected.get(name):
                raise ModError(f'文件校验失败（新增、缺失或内容变化）：{name}')
        fingerprint = ''
        if 'manifest.sig' in files and not signing:
            sig = _json(files['manifest.sig'].read_bytes())
            try:
                if sig['algorithm'] != 'Ed25519':
                    raise ModError('签名算法必须是 Ed25519')
                public = b64decode(sig['public_key'], validate=True)
                Ed25519PublicKey.from_public_bytes(public).verify(
                    b64decode(sig['signature'], validate=True), _signed_content(folder, raw))
                fingerprint = _fingerprint(public)
            except (ValueError, InvalidSignature, TypeError, KeyError) as error:
                raise ModError('签名校验失败，请检查来源或重新签名') from error
        return dict(meta, path=str(folder), fingerprint=fingerprint)
    except (ValueError, TypeError, OSError, AttributeError) as error:
        raise ModError(f'{folder}：{error}') from error


def verify(folder):
    """Return validated metadata with path and signer fingerprint. No trust implied."""
    return _verify(Path(folder))


def update_hashes(folder):
    """Refresh inventory. Keep any old signature visible until explicitly re-signed."""
    return _verify(Path(folder), rewrite=True)


def generate_key(path):
    path = Path(path).absolute()
    if any(parent.suffix.lower() in ENTRIES or parent.name.lower() in {'mods', 'installedmods'}
           for parent in path.resolve().parents):
        raise ModError('请将私钥保存在 Mods 和模组目录以外')
    key = Ed25519PrivateKey.generate()
    with path.open('xb') as output:
        path.chmod(0o600)
        output.write(key.private_bytes(serialization.Encoding.PEM,
                                       serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return _fingerprint(key.public_key().public_bytes_raw())


def sign(folder, key_path):
    folder = Path(folder)
    if Path(key_path).resolve().is_relative_to(folder.resolve()):
        raise ModError('请将私钥保存在模组目录以外')
    _verify(folder, signing=True)
    key = serialization.load_pem_private_key(Path(key_path).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ModError('请选择 Ed25519 私钥')
    sig = key.sign(_signed_content(folder, (folder / 'manifest.json').read_bytes()))
    public = key.public_key().public_bytes_raw()
    _write(folder / 'manifest.sig', _dump(dict(algorithm='Ed25519',
           public_key=b64encode(public).decode(), signature=b64encode(sig).decode())))
    return verify(folder)['fingerprint']


def package(folder, zip_path):
    folder, zip_path = Path(folder), Path(zip_path)
    if zip_path.resolve().is_relative_to(folder.resolve()):
        raise ModError('请在模组文件夹之外保存 ZIP')
    meta = verify(folder)
    # Guard against exporting a developer's PEM key copied in by mistake.
    for name in meta['integrity']['files']:
        with (folder / name).open('rb') as source:
            if re.match(rb'-----BEGIN (?:\w+ )*PRIVATE KEY-----', source.read(96).lstrip()):
                raise ModError(f'请在导出前移走疑似私钥文件：{name}，并重新计算哈希和签名')
    with zip_path.open('xb') as dest, ZipFile(dest, 'w', ZIP_DEFLATED) as zip_file:
        for name in ['manifest.json', *meta['integrity']['files'],
                     *(['manifest.sig'] if meta['fingerprint'] else [])]:
            zip_file.write(folder / name, folder.name + '/' + name)


def _by_id(infos):
    mods = {}
    for info in infos:
        mid = info['id']
        if mid in mods:
            raise ModError(f'id 冲突 {mid}：{mods[mid]["path"]} 与 {info["path"]}')
        mods[mid] = info
    return mods


def _order(infos):
    mods = _by_id(infos)
    deps = {mid: dependencies(info) for mid, info in mods.items()}
    for mid, info in mods.items():
        for other in info.get('conflicts', []):
            if other in mods:
                raise ModError(f'模组冲突：{mid} 与 {other}')
        for other, spec in deps[mid].items():
            if other not in mods or (spec and mods[other]['version'] not in SpecifierSet(spec)):
                raise ModError(f'{mid} 需要 {other} {spec or "*"}，请一起添加符合版本要求的依赖')
    try:
        graph = TopologicalSorter(deps)
        return [mods[mid] for mid in graph.static_order()]
    except CycleError as error:
        raise ModError('循环依赖：' + ' → '.join(error.args[1])) from error


def _selection(ids, known):
    picked = {ids} if isinstance(ids, str) else set(ids)
    if not picked:
        raise ModError('请至少选择一个模组')
    if picked - known:
        raise ModError('模组列表已变化，请重新检查：' + '、'.join(sorted(picked - known)))
    return picked


def _removals(infos, catalog, ids):
    """Return the transitive reverse dependency closure, including legacy hooks."""
    reverse = {info['id']: set() for info in infos}
    for info in infos:
        for required in dependencies(info):
            if required in reverse:
                reverse[required].add(info['id'])
    # Early snapshots allowed cross-mod hooks without an explicit dependency.
    owners = {t['path']: t['owner'] for t in catalog.get('tasks', ())}
    for hook in catalog.get('hooks', ()):
        target = owners.get(hook['path'])
        if target in reverse:
            reverse[target].add(hook['owner'])
    removed = _selection(ids, reverse.keys())
    pending = list(removed)
    while pending:
        for mid in reverse[pending.pop()] - removed:
            removed.add(mid)
            pending.append(mid)
    return [mid for mid in reverse if mid in removed]


def _host(home):
    """Cover both a portable executable and a development checkout."""
    programs = {home / 'Editor.exe'}
    sources = {home / 'src'}
    if getattr(sys, 'frozen', False):
        programs.add(Path(sys.executable).resolve())
    else:
        sources.add(Path(__file__).resolve().parent)
    for root in sources:
        if root.exists():
            programs.update(path for path in root.rglob('*')
                            if path.suffix.lower() in {'.py', '.pyw', '.mjs', '.pyd', '.dll'})
    return {path: _hash(path) for path in programs if path.is_file()}


def _bundle_hash(folder):
    return sha256(_dump({p.relative_to(folder).as_posix(): _hash(p)
                         for p in _files(folder)})).hexdigest()


def _record_name(index, record):
    suffix = record.get('suffix', '.eft')  # Old installations contained only EFTs.
    if suffix not in ENTRIES:
        raise ModError('快照中的模组类型无效')
    return f'{index}{suffix}'


def _check_records(base, records, *, indexed):
    names = {_record_name(i, record) for i, record in enumerate(records)}
    if indexed:
        names.add('index.json')
    if {entry.name for entry, _ in _children(base)} != names:
        raise ModError('快照目录有缺失或新增内容')
    for i, record in enumerate(records):
        folder = base / _record_name(i, record)
        if _bundle_hash(folder) != record['sha256']:
            raise ModError(f'{record["id"]} 的模组文件被改动')
        if indexed and verify(folder)['id'] != record['id']:
            raise ModError('快照中的模组 ID 与清单不一致')


class ModStore:
    def __init__(self, home):
        self.home = Path(home).resolve()
        self.mods = self.home / 'Mods'
        self.root = self.home / 'InstalledMods'
        self.versions = self.root / 'versions'
        self.current = self.root / 'current.json'

    def _state(self):
        for path in (self.root, self.versions):
            if os.path.lexists(path) and not _directory(path):
                raise ModError(f'需要目录：{path}')
        if not os.path.lexists(self.current):
            return {'active': None, 'previous': None, 'trusted': {}}
        _directory(self.current)
        try:
            state = _json(self.current.read_bytes())
            if set(state) != {'active', 'previous', 'trusted'} or not isinstance(state['trusted'], dict):
                raise ValueError('索引结构错误')
            return state
        except (OSError, ValueError) as error:
            raise ModError(f'无法读取 {self.current}：{error}') from error

    def _read(self, ref, *, check=False):
        if ref is None:
            return {}, []
        try:
            if not re.fullmatch('[0-9a-f]{32}', ref['version']):
                raise ModError('版本标识无效')
            base = self.versions / ref['version']
            _directory(base)
            index = base / 'index.json'
            _directory(index)
            raw = index.read_bytes()
            if sha256(raw).hexdigest() != ref['sha256']:
                raise ModError('快照索引哈希不符')
            data = _json(raw)
            catalog, records = data['catalog'], data['records']
            if not isinstance(catalog, dict) or not isinstance(records, list):
                raise ModError('快照数据无效')
            if check:
                _check_records(base, records, indexed=True)
            return catalog, [base / _record_name(i, record) for i, record in enumerate(records)]
        except (KeyError, TypeError, OSError, ValueError, AttributeError) as error:
            raise ModError(f'无法验证已安装模组，请检查文件或回退上一版：{error}') from error

    def active(self):
        """Only read the approved menu description. Never walk Mods at startup."""
        return self._read(self._state()['active'])[0]

    def folders(self):
        """Check every installed file immediately before handing paths to a worker."""
        return self._read(self._state()['active'], check=True)[1]

    def installed(self):
        return [verify(folder) for folder in self.folders()]

    def _snapshot(self):
        state = self._state()
        catalog, folders = self._read(state['active'], check=True)
        return state, catalog, [verify(folder) for folder in folders]

    def management(self):
        """Include all candidates and preferences even for pre-extension snapshots."""
        _, catalog, installed = self._snapshot()
        return management(catalog, [info['id'] for info in installed])

    def configure(self, *, choices=None, disabled=None, order=None, expected=None):
        """Change the active providers without re-running any mod or modifying its files."""
        state, catalog, installed = self._snapshot()
        requires = {info['id']: dependencies(info) for info in installed}
        info = management(catalog, requires)
        if expected is not None and expected not in (info, catalog):
            raise ModError('模组列表或配置已变化，请重新检查')
        updated = resolve(info['registry'], requires,
                          choices=info['choices'] if choices is None else choices,
                          disabled=info['disabled'] if disabled is None else disabled,
                          order=info['order'] if order is None else order)
        if updated == info:
            return info
        return self._stage(installed, None, None, save=True, state=state,
                           retained=set(requires), cached=updated)

    def _candidates(self, installed):
        """Only the ID of an already installed source matters, even during edits."""
        known = {info['id'] for info in installed}
        found = []
        for folder in scan(self.mods):
            manifest = folder / 'manifest.json'
            try:
                if os.path.lexists(manifest) and not _directory(manifest):
                    mid = _json(manifest.read_bytes()).get('id')
                    if isinstance(mid, str) and mid in known:
                        continue
            except (ValueError, OSError) as error:
                raise ModError(f'{manifest}：{error}') from error
            info = verify(folder)
            if info['id'] not in known:
                found.append(info)
        return _by_id(found)

    def available(self):
        return list(self._candidates(self.installed()).values())

    def add(self, ids, trial, approve):
        state, catalog, installed = self._snapshot()
        candidates = self._candidates(installed)
        if not candidates:
            raise ModError('Mods 中没有找到尚未添加的 .eft、.emd 或 .edc 模组')
        selected = candidates.keys() if ids is None else _selection(ids, candidates.keys())
        new = [info for mid, info in candidates.items() if mid in selected]
        # Never replace an installed package with a possibly different source copy.
        infos = _order([*installed, *new])
        return self._stage(infos, trial, approve, save=True, state=state,
                           retained=[i['id'] for i in installed], previous=catalog)

    def removal_plan(self, ids):
        _, catalog, installed = self._snapshot()
        return _removals(installed, catalog, ids)

    def remove(self, ids, *, confirmed):
        """Drop selected mods and dependents without importing any Python code."""
        state, catalog, installed = self._snapshot()
        removed = set(_removals(installed, catalog, ids))
        if removed != set(confirmed):
            raise ModError('连带删除范围已变化，请重新确认')
        remaining = [info for info in installed if info['id'] not in removed]
        # Preserve registration order and strip both tasks and hooks. An explicit
        # empty catalog keeps the last deleted preset from reappearing on launch.
        if 'registry' in catalog:
            registry = {key: [item for item in catalog['registry'][key] if item['owner'] not in removed]
                        for key in GROUPS}
            requires = {info['id']: dependencies(info) for info in remaining}
            filtered = inherit(registry, requires, catalog, requires)
        else:
            filtered = {key: [item for item in catalog.get(key, ()) if item['owner'] not in removed]
                        for key in ('tasks', 'hooks')}
        return self._stage(remaining, None, None, save=True, state=state,
                           retained={i['id'] for i in remaining}, cached=filtered)

    def disable(self):
        state = self._state()
        if state['active']:
            _write(self.current, _dump(dict(state, previous=state['active'], active=None)))

    def rollback(self):
        state = self._state()
        if not state['previous']:
            raise ModError('没有可恢复的上一版')
        catalog, _ = self._read(state['previous'], check=True)
        _write(self.current, _dump(dict(state, active=state['previous'], previous=state['active'])))
        return catalog

    def install(self, trial, approve):
        """Compatibility for callers adding all undiscovered IDs."""
        return self.add(None, trial, approve)

    def test(self, folder, trial, approve):
        info = verify(folder)
        state, catalog, installed = self._snapshot()
        known = _by_id(installed)
        needed = set()
        pending = list(dependencies(info))
        while pending:
            mid = pending.pop()
            if mid != info['id'] and mid in known and mid not in needed:
                needed.add(mid)
                pending.extend(dependencies(known[mid]))
        batch = [m for m in installed if m['id'] in needed]
        return self._stage(_order([*batch, info]), trial, approve, save=False, state=state,
                           retained=needed, previous=catalog)

    def _stage(self, infos, trial, approve, *, save, state, retained, cached=None, previous=None):
        trust = state['trusted'].copy()
        self.versions.mkdir(parents=True, exist_ok=True)
        base = self.versions / uuid4().hex
        base.mkdir()
        committed = False
        try:
            records, folders = [], []
            for i, info in enumerate(infos):
                source = Path(info['path'])
                suffix = source.suffix.lower()
                dest = base / f'{i}{suffix}'
                before = _bundle_hash(source)
                shutil.copytree(source, dest, symlinks=True)
                if _bundle_hash(dest) != before or dict(verify(dest), path=str(source)) != info:
                    raise ModError(f'{source} 在复制期间发生变更，请重试')
                mid, fingerprint = info['id'], info['fingerprint']
                if mid in trust:
                    if trust[mid] != fingerprint or not fingerprint:
                        raise ModError(f'{mid} 与之前的签名者不一致或签名已移除')
                elif mid not in retained and not approve(info):
                    raise ModError(f'未授权运行 {mid}，已取消')
                if fingerprint:
                    trust[mid] = fingerprint
                records.append({'id': mid, 'sha256': before, 'suffix': suffix})
                folders.append(dest)

            # Users can leave a trust prompt open while staged files change.
            _check_records(base, records, indexed=False)
            if trial is None:
                catalog = cached
            else:
                host = _host(self.home)
                try:
                    if retained and previous and 'registry' in previous:
                        # Reuse the verified declarations of installed packages, including
                        # disabled ones. Never import them as a side effect of adding a mod.
                        fresh = [folder for folder, record in zip(folders, records)
                                 if record['id'] not in retained]
                        added = trial(fresh, declarations_only=True)
                        owners = {item['owner'] for key in GROUPS for item in added[key]}
                        if owners != {record['id'] for record in records} - set(retained):
                            raise ModError('注册结果与本次添加的模组 ID 不一致')
                        registry = {key: [item for item in previous['registry'][key]
                                          if item['owner'] in retained] + added[key]
                                    for key in GROUPS}
                        catalog = {'registry': registry}
                    else:
                        # Pre-registry snapshots had no disable switch. Rebuild their
                        # declarations once before they can participate in selection.
                        catalog = trial(folders.copy())
                finally:
                    # Check even when register() raises. Nothing is activated on failure.
                    if _host(self.home) != host:
                        raise ModError('Editor 本体在试运行期间发生变更，拒绝安装。请检查程序文件')
            if not isinstance(catalog, dict):
                raise ModError('模组试运行没有返回菜单')
            if previous is not None and 'registry' in catalog:
                requires = {info['id']: dependencies(info) for info in infos}
                catalog = inherit(catalog['registry'], requires, previous, retained)
            raw = _dump({'catalog': catalog, 'records': records})
            with (base / 'index.json').open('xb') as index:
                index.write(raw)
            ref = {'version': base.name, 'sha256': sha256(raw).hexdigest()}
            self._read(ref, check=True)
            if self._state() != state:
                raise ModError('模组索引在操作期间发生变更，请重试')
            if save:
                updated = dict(trusted=trust, active=ref, previous=state['active'] or state['previous'])
                _write(self.current, _dump(updated))
                committed = True
            return catalog
        finally:
            if not committed and base.exists() and not base.is_symlink() and not base.is_junction():
                shutil.rmtree(base, ignore_errors=True)
