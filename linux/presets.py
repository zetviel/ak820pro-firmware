"""Local profile library. Loading stages edits, writing is always explicit."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from gi.repository import Gtk
from editors import row, button
from theme import style


def write_json(path,data):
    with NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(data,f,ensure_ascii=False,indent=2)
            f.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def validate_extras(data,size):
    if sum(len(v.encode('latin1'))+1 for v in data['Macros'])>size:
        raise ValueError('Макросы не помещаются в память клавиатуры')
    if 'Colors' in data:
        colors = data['Colors']
        if not isinstance(colors,list) or len(colors)!=81 or any(
              c is not None and (not isinstance(c,list) or len(c)!=3 or
              any(type(v)!=int or not 0<=v<=255 for v in c)) for c in colors):
            raise ValueError('Некорректный рисунок RGB')


class Presets(Gtk.Box):
    def __init__(self,panel,folder,validate):
        super().__init__(orientation=Gtk.Orientation.VERTICAL,spacing=12,border_width=16)
        self.panel,self.folder,self.validate = panel,folder,validate
        folder.mkdir(mode=0o700,exist_ok=True)
        self.add(Gtk.Label(label='Мои пресеты',xalign=0))
        self.name = Gtk.Entry(placeholder_text='Название, например «Работа»',hexpand=True)
        self.add(row(self.name,style(button('Сохранить текущие настройки',self.save),'primary')))
        self.list = Gtk.ListBox()
        self.list.set_placeholder(Gtk.Label(label='Сохраните текущие настройки или импортируйте JSON'))
        self.list.connect('row-selected',self.selected)
        scroll = Gtk.ScrolledWindow()
        scroll.add(self.list)
        self.pack_start(scroll,True,True,0)
        self.add(row(button('Открыть в редакторе',self.load),button('Импорт JSON',lambda:self.file(False)),
                     button('Экспорт выбранного',lambda:self.file(True)),button('Удалить',self.remove)))
        self.add(style(Gtk.Label(xalign=0,wrap=True,label='Профиль включает экран, раскладку, макросы, RGB и рисунок. '
            'Проверьте импортированные команды перед записью. Рисунок можно применить отдельно.'),'hint'))
        self.refresh()

    def selected(self,_,item):
        if item:
            self.name.set_text(item.path.stem)

    def refresh(self,focus=None):
        for child in self.list.get_children():
            child.destroy()
        for path in sorted(self.folder.glob('*.json')):
            item = Gtk.ListBoxRow()
            item.path = path
            item.add(Gtk.Label(label=path.stem,margin=12,xalign=0,ellipsize=3))
            self.list.add(item)
            if path==focus:
                self.list.select_row(item)
        self.list.show_all()

    def confirm(self,text):
        dialog = Gtk.MessageDialog(transient_for=self.panel,modal=True,buttons=Gtk.ButtonsType.YES_NO,text=text)
        try:
            return dialog.run()==Gtk.ResponseType.YES
        finally:
            dialog.destroy()

    def path(self):
        item = self.list.get_selected_row()
        if not item:
            raise ValueError('Выберите пресет')
        return item.path

    def read(self,path):
        if path.stat().st_size>1024*1024:
            raise ValueError('Файл больше 1 МБ')
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data,dict):
            raise ValueError('Ожидается объект JSON')
        data.setdefault('HomeMode',self.panel.original['HomeMode'])
        self.validate(data,len(self.panel.original['Macros']))
        validate_extras(data,self.panel.size)
        return data

    def store(self,name,data):
        name = name.strip()
        if not name or name.startswith('.') or '/' in name or '\\' in name or not name.isprintable():
            raise ValueError('Укажите название без разделителей пути')
        path = self.folder/(name+'.json')
        if path.exists() and not self.confirm(f'Заменить «{name}»?'):
            return
        write_json(path,dict(data,Name=name))
        self.refresh(path)
        self.panel.message.set_text('Сохранено в библиотеке · '+name)

    def save(self):
        try:
            self.store(self.name.get_text(),dict(self.panel.profile(),Colors=self.panel.paint.studio.colors))
        except Exception as e:
            self.panel.message.set_text(str(e))

    def load(self):
        try:
            data = self.read(self.path())
            if not self.confirm('Заменить текущие правки в редакторе настройками пресета?'):
                return
            self.panel.populate(data)
            if 'Colors' in data and self.confirm('Показать рисунок на клавиатуре сейчас? Для постоянного хранения сохраните рисунок во вкладке «Рисование».'):
                self.panel.paint.replace(tuple(tuple(c) if c else None for c in data['Colors']))
            self.panel.tabs.set_current_page(0)
            self.panel.message.set_text('Пресет открыт · проверьте настройки и нажмите «Записать изменения»')
        except Exception as e:
            self.panel.message.set_text(str(e))

    def remove(self):
        try:
            path = self.path()
            if self.confirm(f'Удалить «{path.stem}» из библиотеки?'):
                path.unlink()
                self.refresh()
                self.name.set_text('')
        except Exception as e:
            self.panel.message.set_text(str(e))

    def file(self,save):
        dialog = Gtk.FileChooserDialog(title='Пресет AK820',transient_for=self.panel,
                  action=Gtk.FileChooserAction.SAVE if save else Gtk.FileChooserAction.OPEN)
        dialog.add_buttons('Отмена',Gtk.ResponseType.CANCEL,'Экспорт' if save else 'Импорт',Gtk.ResponseType.OK)
        try:
            if save:
                source = self.path()
                dialog.set_current_name(source.name)
                dialog.set_do_overwrite_confirmation(True)
            if dialog.run()!=Gtk.ResponseType.OK:
                return
            path = Path(dialog.get_filename())
            if save:
                write_json(path,self.read(source))
                self.panel.message.set_text('Экспортирован файл '+path.name)
            else:
                self.store(path.stem,self.read(path))
        except Exception as e:
            self.panel.message.set_text(f'Ошибка пресета · {e}')
        finally:
            dialog.destroy()
