"""Exercise the installed document providers in a disposable project, including frozen builds."""
import gc
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from unittest.mock import patch

from editor_settings import EditorSettings
from editor_theme import ACCENT, BG, readable
from mod_dialogs import _create
from mod_store import update_hashes
from mod_worker import trial


def check_colors(app):
    """Resolve Tk's actual state maps, including inherited clam overrides."""
    style = ttk.Style(app)
    for kind in ('TNotebook.Tab', 'Mod.TNotebook.Tab', 'Docs.TNotebook.Tab'):
        assert 'Editor.tabmark' in str(style.layout(kind))
        selected = style.lookup(kind, 'background', ('selected',))
        assert selected != style.lookup(kind, 'background')
        assert selected == style.lookup(kind, 'background', ('selected', 'active'))
        assert readable(ACCENT, selected, 3) == ACCENT
        for state in ((), ('active',), ('selected',), ('disabled',), ('selected', 'focus')):
            surface = style.lookup(kind, 'background', state)
            assert style.lookup(kind, 'lightcolor', state) == surface
            assert style.lookup(kind, 'darkcolor', state) == surface
    for kind in ('TNotebook.Tab', 'Docs.TNotebook.Tab', 'Mod.TNotebook.Tab', 'Treeview.Heading',
                 'Treeview', 'Media.Treeview', 'TButton', 'Menu.TButton', 'Format.TButton',
                 'TCheckbutton', 'TEntry', 'TCombobox', 'Muted.TLabel', 'Error.TLabel', 'Valid.TLabel'):
        field = 'fieldbackground' if kind in ('TEntry', 'TCombobox') else 'background'
        states = [(), ('disabled',), ('focus',)]
        if not kind.endswith('TLabel'):
            states.extend([('active',), ('pressed',), ('selected',), ('selected', 'active'),
                           ('disabled', 'active'), ('readonly', 'focus')])
        for state in states:
            ink = style.lookup(kind, 'foreground', state)
            surface = style.lookup(kind, field, state)
            assert readable(ink, surface) == ink, (kind, state, ink, surface)


def check_extensions(app, content, press):
    import blog_preview
    import html_preview
    import writing_extensions
    from settings_dialog import PREVIEWS, FRONT_MODES
    from writing_extensions import items

    # This self-test pumps update() without a mainloop. Finalize controls from
    # the previous fixtures on Tk's thread before starting the worker tests.
    gc.collect()
    check_colors(app)

    def wait(window):
        deadline = time.monotonic() + 45
        while window.running and time.monotonic() < deadline:
            app.update()
            time.sleep(.02)
        assert not window.running and not errors, errors

    old = app.settings
    project = content.parent.parent
    home = project / 'writing-tests'
    home.mkdir()
    app.settings = EditorSettings(home)
    app.settings.save(project='..', article_dir='src/content', auto_save=False)
    store = app.mods.store
    one = _create(store.mods, 'sample.one', '.emd')
    theme = _create(store.mods, 'sample.theme', '.edc')
    with (theme / 'decoration.py').open('w', encoding='utf8') as script:
        script.write('def register(editor):\n    editor.style.set("button.radius", 9)\n')
        for area in ('window.background', 'panel.background', 'button.background', 'button.hover',
                     'button.selected', 'tree.background', 'document.background',
                     'document.selection', 'code.background'):
            script.write(f'    editor.style.set("{area}", "#f5f5f5")\n')
    update_hashes(theme)
    two = _create(store.mods, 'sample.two', '.emd')
    (two / 'editor.py').write_text("""def register(md):
    md.commands.add("hello", "插入内容", hello)
    md.preview.register("测试模板", render)
    md.imports.override("link.markup", link)

def hello(ctx):
    return "你好 {n} {cursor}世界"

def render(ctx):
    return ctx.render_template("example.html", label="模组预览")

def link(ctx):
    return "[自定义](" + ctx.url + ")"
""", encoding='utf8')
    template = two / 'example.html'
    template.write_text('<main>{{label}} {{content}}</main>', encoding='utf8')
    update_hashes(two)
    errors = []
    app.settings_button.invoke()
    app.update()
    settings = app.grab_current()
    tabs = next(w for w in settings.winfo_children() if isinstance(w, ttk.Notebook))
    tabs.select(1)
    app.update()
    page = tabs.nametowidget(tabs.select())
    fields = [w for w in page.winfo_children() if isinstance(w, ttk.Combobox)]
    fields[0].set(FRONT_MODES['auto'])
    fields[1].set(PREVIEWS['html'])
    entry = next(w for w in page.winfo_children() if type(w) is ttk.Entry)
    assert entry.winfo_ismapped() and not entry.instate(['disabled'])
    entry.insert(0, template.relative_to(project).as_posix())
    buttons = {w.cget('text'): w for frame in [page, *settings.winfo_children()]
               for w in frame.winfo_children() if isinstance(w, ttk.Button)}
    with patch.object(messagebox, 'showinfo') as info:
        buttons['检查模板'].invoke()
        assert info.called
    buttons['保存'].invoke()
    assert EditorSettings(home).data['preview_mode'] == 'html'
    assert EditorSettings(home).data['preview_template'] == template.relative_to(project).as_posix()
    gc.collect()
    with patch.object(messagebox, 'showerror', side_effect=lambda *a, **kw: errors.append(a)):
        store.add(['sample.one'], trial, lambda _: True)
        store.add(['sample.two', 'sample.theme'], trial, lambda _: True)
        app.mods.refresh()
        app.update()
        assert app.decoration['button.radius'] == 9
        check_colors(app)
        assert items(app, 'command')[0]['owner'] == 'sample.one'
        dialog = app.mods.open_editor()
        for folder in (one, theme, two):
            dialog.open(folder)
            assert not dialog.dirty()
        dialog.close()
        manager = app.mods.manage()
        wait(manager)
        key = 'command:hello'
        manager.features.focus(key)
        manager.features.selection_set(key)
        def choose():
            popup = app.grab_current()
            try:
                listing = next(w for w in popup.body.winfo_children() if isinstance(w, tk.Listbox))
                assert listing.curselection() == (0,)
                press(listing, '<Up>')
                assert listing.curselection() == (3,)
                press(listing, '<Down>')
                press(listing, '<Down>')
                press(listing, '<Return>')
            except Exception as exc:
                errors.append(exc)
                popup.destroy()
        app.after(100, choose)
        manager.choose()
        assert not errors, errors
        assert manager.choices[key] == 'sample.two'
        assert store.active()['selected'][key] == 'sample.one'
        manager.save()
        wait(manager)
        assert items(app, 'command')[0]['owner'] == 'sample.two'
        app.settings.data.update(frontmatter_mode='auto', preview_mode='mod')
        path = content / 'Exp' / 'plain.md'
        path.write_text('普通文章\n\n', encoding='utf8')
        app.show_editor()
        picker = app.grab_current()
        picker.destroy()
        app.edit_body(content, path)
        app.update()
        text = app.body_editor
        for key, bg in [('foreground', 'background'), ('insertbackground', 'background'),
                        ('selectforeground', 'selectbackground')]:
            assert text.cget(key) == readable(text.cget(key), text.cget(bg))
        for tag in ('code', 'syntax_keyword', 'syntax_comment', 'syntax_number'):
            ink = text.tag_cget(tag, 'foreground')
            assert ink == readable(ink, text.code_bg)
        resources = app.resources
        for name in reversed(resources.buttons):
            resources.buttons[name].invoke()
            assert resources.kind == name
            for key, button in resources.buttons.items():
                assert button.instate(['!disabled', 'selected' if key == name else '!selected'])
        assert not app.document_front and text.get('1.0', 'end-1c') == '普通文章\n\n'
        text.insert('end-1c', '/hello')
        text.mark_set('insert', 'end-1c')
        text.focus_force()
        app.update()
        text.writing_tools.slash()
        assert text.writing_tools.choices[0] == 'hello'
        text.writing_tools.run()
        assert not errors, errors
        assert text.get('3.0','3.end') == '你好 01 世界'
        text.edit_undo()
        assert text.get('3.0','3.end') == '/hello'
        text.edit_redo()
        assert text.import_files([path], 'drop', text.type_text)
        assert '[自定义](plain.md)' in text.get('1.0', 'end-1c')
        packet = blog_preview._snapshot(app, project, astro=False)
        for mode, kwargs in [('default', {}), ('template', {'template': template}), ('mod', {'mod':app})]:
            html, _, _ = html_preview.render(packet, project, '/test/', 'test', **kwargs)
            assert '普通文章' in html
            if mode == 'mod':
                assert '模组预览' in html
        assert path.read_text(encoding='utf8') == '普通文章\n\n'
        assert app.save_body()
        assert path.read_text(encoding='utf8').startswith('普通文章')
        with patch.object(writing_extensions, 'notify', return_value=True) as events:
            with patch.object(filedialog, 'asksaveasfilename', return_value=''):
                assert not app.save_as() and not events.called
            with patch.object(filedialog, 'asksaveasfilename', return_value=str(path)):
                assert app.save_as()
            assert [x.args[1] for x in events.call_args_list] == ['before_save', 'after_save']
            events.reset_mock()
            copy = path.with_name('copy.md')
            with patch.object(filedialog, 'asksaveasfilename', return_value=str(copy)):
                assert app.save_as()
            assert [x.args[1] for x in events.call_args_list] == ['before_save', 'after_save']
            assert events.call_args_list[0].kwargs['path'] == copy
        with patch.object(writing_extensions, 'notify', return_value=False), \
                patch.object(messagebox, 'askyesno', side_effect=[False, True]):
            assert not app.leave_document()
            assert app.leave_document()
        app.show_categories()
        store.rollback()
        app.mods.refresh()
        assert items(app, 'command')[0]['owner'] == 'sample.one'
        app.settings = old
        app.mods.refresh()
        assert app.decoration == {}
        assert ttk.Style(app).lookup('.', 'background') == BG
        check_colors(app)
        assert not errors, errors
