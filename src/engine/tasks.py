import json
from pathlib import Path
from shutil import copyfileobj

from .core import ArticlePrompt, contained_path, markdown_files, read, split_document
from . import formatting as fmt
from .data import article_data, board_data
from .fixing import svg_files, quote_files
from .migrate_images import migrate
from .extract_base64 import extract
from .publishing import publish_articles

TASKS = {
    '处理文章（图片、元数据、附件）': 'process',
    '生成数据（目录、题目、信息板）': 'data',
    '修复 SVG': 'svg',
    '运行原测试脚本': 'test',
    '只提取图片': 'images',
    '迁移图片': 'migrate-images',
    '提取 Base64 文件': 'extract-base64',
    '只填写元数据': 'metadata',
    '只插入下载链接（CTF）': 'downloads',
    '只清理 details': 'details',
    '只清理 font': 'font',
    '单引号转换工具': 'quotes',
    '只生成目录数据': 'catalog',
    '只生成题目数据': 'questions',
    '只生成信息板数据': 'boards',
    '发布': 'publish',
}
CATEGORIES = {
    '格式化文档': ('处理文章（图片、元数据、附件）', '只提取图片', '迁移图片', '提取 Base64 文件', '只填写元数据', '只插入下载链接（CTF）', '只清理 details', '只清理 font'),
    '批量处理数据': ('生成数据（目录、题目、信息板）', '发布', '只生成目录数据', '只生成题目数据', '只生成信息板数据'),
    '修复文档': ('修复 SVG', '单引号转换工具', '运行原测试脚本'),
}


PROCESS_OPTIONS = {'details': '清理 details', 'images': '提取图片', 'font': '清理 font',
                   'metadata': '填写元数据', 'downloads': '插入下载链接（仅 CTF）',
                   'move': '处理后询问是否移动文章'}


def process_selection(options, collection):
    selected = set(PROCESS_OPTIONS if options is None else options)
    if not selected or selected - PROCESS_OPTIONS.keys():
        raise ValueError('请至少选择一项有效的文章处理功能。')
    if collection != 'CTF':
        selected.discard('downloads')
    if not selected:
        raise ValueError('当前规则下没有可执行功能。')
    order = ('details', 'metadata', 'directories', 'images', 'font', 'downloads', 'move')
    if 'metadata' not in selected and selected.intersection(('images', 'downloads')):
        selected.add('directories')
    return tuple(key for key in order if key in selected)


DATA_OPTIONS = {'catalog': '目录数据', 'questions': '题目数据', 'boards': '信息板数据'}


def data_selection(options):
    selected = set(DATA_OPTIONS if options is None else options)
    if not selected or selected - DATA_OPTIONS.keys():
        raise ValueError('请至少选择一项有效的数据生成功能。')
    return tuple(key for key in DATA_OPTIONS if key in selected)


def workflow_steps(task, collection, options=None):
    """Ordered stage titles shared with the GUI."""
    operation = TASKS[task]
    labels = {'directories': '填写资源目录', 'details': '移除折叠标签', 'font': '清理字体标签', 'images': '提取图片',
              'metadata': '填写元数据', 'downloads': '插入附件链接',
              'migrate-images': '迁移图片', 'extract-base64': '提取 Base64 文件',
              'svg': '修复 SVG', 'quotes': '单引号转换', 'test': '检查测试项目'}
    steps = ['准备']
    if operation == 'publish':
        steps.append(collection + (' / 选择并取消发布' if options and options.get('reverse') else ' / 选择并发布草稿'))
        if options and options.get('auto_data'):
            steps += workflow_steps('生成数据（目录、题目、信息板）', collection, options['data'])[1:-1]
    elif operation == 'process':
        for key in process_selection(options, collection):
            steps.append(f'{collection} / ' + ('移动处理后的文章' if key == 'move' else labels[key]))
    elif operation in ('data', 'boards', 'catalog', 'questions'):
        selected = data_selection(options) if operation == 'data' else (operation,)
        if 'boards' in selected:
            steps.append('信息板数据')
        if 'catalog' in selected or 'questions' in selected:
            steps.append(collection + ' / 按博客正式集合完整重建数据（排除 _ 开头的文件与目录）')
    else:
        if operation == 'images' or (operation == 'downloads' and collection == 'CTF'):
            steps.append(collection + ' / 填写资源目录')
        steps.append(f'{collection} / {labels[operation]}')
    return steps + ['完成汇总']


def move_processed_articles(ctx, files):
    ctx.log('阶段', f'{ctx.collection} / 移动处理后的文章')
    if ctx.errors:
        ctx.log('跳过', '文档处理有错误，文章保留在 _Prepare。')
        return

    root = ctx.collection_root(ctx.collection)
    while True:
        directory = ctx.ask_directory(f'移动到 {root} 下的哪个目录？可输入路径或拖入文件夹，留空跳过。', root)
        if directory is None:
            return
        try:
            destinations = {
                file: contained_path(directory, file.relative_to(ctx.prepare).as_posix())
                for file in files
            }
            for target in destinations.values():
                if target.is_relative_to(ctx.prepare):
                    raise ValueError('目标不能在 _Prepare 内')
                if target.exists():
                    raise ValueError(f'目标已存在：{target}')
            break
        except (ValueError, OSError) as error:
            ctx.log('提示', f'{error}；请选择其他目录。')

    def move(file):
        target = destinations[file]
        target.parent.mkdir(parents=True, exist_ok=True)
        # 独占创建目标文件，支持跨盘移动且不会覆盖同名文件。
        created = False
        try:
            with file.open('rb') as source, target.open('xb') as output:
                created = True
                copyfileobj(source, output)
            ctx.check()
            file.unlink()
        except Exception:
            if created:
                target.unlink()
            raise
        ctx.log('成功', f'已移动到 {ctx.display_path(target)}')

    ctx.each(files, move)


def import_articles(ctx):
    while True:
        answer = ctx.ask(ArticlePrompt('_Prepare 没有可处理文章，请拖入 Markdown 文件或输入文件路径；留空跳过。'))
        if not answer:
            return
        try:
            names = json.loads(answer) if answer.startswith('[') else [answer.strip('"')]
            if not isinstance(names, list) or not names:
                raise ValueError('请提供 Markdown 文件')
            sources = [Path(name).resolve() for name in names]
            targets = [contained_path(ctx.prepare, file.name) for file in sources]
            if len(set(targets)) != len(targets):
                raise ValueError('所选文件中有重名文章')
            for source, target in zip(sources, targets):
                if not source.is_file() or source.suffix.lower() != '.md' or source.name.startswith('_'):
                    raise ValueError('请选择名称不以 _ 开头的 .md 文章')
                if target.exists():
                    raise ValueError(f'目标已存在：{target}')
            contents = [file.read_bytes() for file in sources]
        except (ValueError, TypeError, OSError) as error:
            ctx.log('提示', f'{error}；请重新拖入或输入。')
            continue
        for target, content in zip(targets, contents):
            ctx.write(target, content)
        return


def generate_data(ctx, selected, skip=False):
    if 'boards' in selected:
        ctx.check()
        ctx.log('阶段', '信息板数据')
        if skip:
            ctx.log('跳过', '没有成功更新文章状态或本次存在错误，未生成数据。')
        else:
            board_data(ctx)
    if 'catalog' in selected or 'questions' in selected:
        ctx.check()
        ctx.log('阶段', ctx.collection + ' / 按博客正式集合完整重建数据（排除 _ 开头的文件与目录）')
        if skip:
            ctx.log('跳过', '没有成功更新文章状态或本次存在错误，未生成数据。')
        else:
            mode = 'both' if 'catalog' in selected and 'questions' in selected else ('catalog' if 'catalog' in selected else 'questions')
            article_data(ctx, ctx.collection, mode)


def run_task(ctx, task, options=None):
    selected = process_selection(options, ctx.collection) if TASKS[task] == 'process' else ()
    ctx.log('阶段', '准备')
    operation = TASKS[task]
    data_selected = data_selection(options) if operation == 'data' else (operation,)
    ctx.log('开始', task)
    if operation not in ('publish', 'test', 'catalog', 'questions') and not (operation == 'data' and 'boards' not in data_selected) and not ctx.prepare.is_dir():
        raise ValueError('输入目录下不存在 _Prepare：' + str(ctx.prepare))
    if task in CATEGORIES['格式化文档'] and not markdown_files(ctx.prepare):
        import_articles(ctx)
    ctx.log('信息', '输入：' + str(ctx.prepare))
    ctx.log('信息', '博客输出：' + str(ctx.project))

    def stage(name, collection, files):
        ctx.check()
        stage_name = {'directories': '填写资源目录', 'details': '移除折叠标签', 'font': '清理字体标签', 'images': '提取图片', 'metadata': '填写元数据', 'downloads': '插入附件链接'}[name]
        ctx.log('阶段', f'{collection} / {stage_name}')

        def apply(file):
            if name in ('details', 'font'):
                _, front, body = split_document(read(file))
                transform = fmt.clean_details if name == 'details' else fmt.clean_fonts
                ctx.write(file, front + transform(body))
            elif name == 'images':
                fmt.images(ctx, file)
            elif name in ('metadata', 'directories'):
                steps = selected if operation == 'process' else (operation,)
                if name == 'metadata':
                    fmt.metadata(ctx, file, collection, steps)
                else:
                    fmt.prepare_directories(ctx, file, collection, steps)
            elif name == 'downloads':
                fmt.downloads(ctx, file)
        ctx.each(files, apply)

    if operation == 'publish':
        auto = bool(options and options.get('auto_data'))
        selected_data = data_selection(options['data']) if auto else ()
        if auto and 'boards' in selected_data and not ctx.prepare.is_dir():
            raise ValueError('自动生成信息板数据需要包含 _Prepare 的输入父目录。')
        reverse = bool(options and options.get('reverse'))
        ctx.log('阶段', ctx.collection + (' / 选择并取消发布' if reverse else ' / 选择并发布草稿'))
        published = publish_articles(ctx, reverse)
        if auto:
            generate_data(ctx, selected_data, skip=not published or bool(ctx.errors))
    elif operation == 'process':
        files = markdown_files(ctx.prepare)
        for name in selected:
            if name != 'move':
                stage(name, ctx.collection, files)
        if 'move' in selected and files:
            move_processed_articles(ctx, files)
        elif 'move' in selected:
            ctx.log('阶段', ctx.collection + ' / 移动处理后的文章')
            ctx.log('跳过', '没有可移动的文章。')
    elif operation in ('images', 'metadata', 'details', 'font', 'downloads'):
        if operation == 'downloads' and ctx.collection != 'CTF':
            ctx.log('阶段', ctx.collection + ' / 插入附件链接')
            ctx.log('跳过', '下载链接功能仅处理 CTF')
        else:
            files = markdown_files(ctx.prepare)
            if operation in ('images', 'downloads'):
                stage('directories', ctx.collection, files)
            stage(operation, ctx.collection, files)
    elif operation == 'migrate-images':
        ctx.log('阶段', ctx.collection + ' / 迁移图片')
        ctx.each(markdown_files(ctx.prepare), lambda file: migrate(ctx, file))
    elif operation == 'extract-base64':
        ctx.log('阶段', ctx.collection + ' / 提取 Base64 文件')
        ctx.each(markdown_files(ctx.prepare), lambda file: extract(ctx, file))
    elif operation in ('data', 'boards', 'catalog', 'questions'):
        generate_data(ctx, data_selected)
    elif operation == 'svg':
        ctx.log('阶段', ctx.collection + ' / 修复 SVG')
        svg_files(ctx)
    elif operation == 'quotes':
        ctx.log('阶段', ctx.collection + ' / 单引号转换')
        quote_files(ctx)
    elif operation == 'test':
        ctx.log('阶段', ctx.collection + ' / 检查测试项目')
        ctx.log('信息', '旧测试脚本没有启用的测试内容，当前没有待执行项目。')
    ctx.log('阶段', '完成汇总')
    ctx.log('完成', f'{task} · 错误 {ctx.errors} 项')
    if ctx.saved:
        ctx.log('备份', str(ctx.backup_root))
    ctx.log('完成', 'Complete！')
