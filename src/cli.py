"""Optional command-line entry; shares the same native Python engine as the GUI."""
import argparse
import sys
import datetime as dt
from engine.core import Context, Cancelled
from engine.tasks import TASKS, run_task


def main():
    parser = argparse.ArgumentParser(description='Editor')
    parser.add_argument('--project', default='.')
    parser.add_argument('--articles', default='src/content', help='文章目录，相对于项目根目录')
    parser.add_argument('--source', help='输入父目录，实际读取其 _Prepare 子目录；省略时交互询问')
    parser.add_argument('--collection', choices=['CTF', 'DF'], default='CTF')
    parser.add_argument('--task', default='process', choices=list(TASKS.values()))
    parser.add_argument('--no-backup', action='store_true')
    args = parser.parse_args()
    if not args.source and args.task in ('catalog', 'questions'):
        args.source = args.project
    if not args.source:
        print(f'[{dt.datetime.now():%H:%M:%S}] [输入] 输入父目录（其中需包含 _Prepare）', flush=True)
        try:
            args.source = input('> ').strip().strip('"')
        except (EOFError, KeyboardInterrupt):
            return 130
        if not args.source:
            return 130
    task = next(label for label, name in TASKS.items() if name == args.task)
    ctx = Context(args.project, lambda text: print(text, end='', flush=True),
                  lambda _: input('> '), backup=not args.no_backup,
                  source=args.source, collection=args.collection, articles=args.articles)
    try:
        run_task(ctx, task)
        return 1 if ctx.errors else 0
    except (Cancelled, KeyboardInterrupt, EOFError):
        ctx.log('停止', '操作已停止')
        return 130
    except Exception as error:
        ctx.log('错误', str(error))
        return 1


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    raise SystemExit(main())
