"""UI-003A: satu workspace konfirmasi Admin; service lama tetap pemilik keputusan."""
from __future__ import annotations

import asyncio
from decimal import Decimal, InvalidOperation
from . import live_refresh as live
from app import realtime, session
from .session_gate import SessionGate
from prompt_toolkit.filters import Condition
from prompt_toolkit.layout import Dimension, HSplit, Window
from prompt_toolkit.layout.containers import WindowAlign
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.utils import get_cwidth

from .auth_workspace import AuthWorkspace, Field, bounded_lines
from .admin_workspace import (
    CONTENT_WIDTH, MENU_WIDTH, CARD_GAP, Snapshot, band, clean, clip, pad,
    dashboard_card, line, fragments, menu_rows, priority_pages, changed_metrics,
    paginate_blocks, _compact_section,
)


def value(item, key, default='—'):
    result=item.get(key)
    if result is None or result=='':
        return default
    if hasattr(result,'strftime'):
        return result.strftime('%d %b %Y %H:%M')
    return clean(result)


def yes(value):
    return 'Ya' if value else 'Tidak'


def rupiah(amount):
    try:
        n=Decimal(str(amount))
        if not n.is_finite():
            return '—'
        result=f'{n:,.2f}'.translate(str.maketrans({',':'.','.':','}))
        return 'Rp'+(result[:-3] if result.endswith(',00') else result)
    except (InvalidOperation,ValueError):
        return '—'


def wrap(value,width):
    """No data lost in the full-detail page, even for long Unicode names."""
    width=max(1,width)
    rest=clean(value)
    rows=[]
    while rest:
        end=0
        for i,ch in enumerate(rest):
            if get_cwidth(rest[:i+1])>width:
                break
            end=i+1
        if end==0:
            rows.append('…')
            rest=rest[1:]
            continue
        split=rest.rfind(' ',0,end+1) if end<len(rest) else -1
        end=split if split>0 else end
        rows.append(rest[:end])
        rest=rest[end:].lstrip()
    return rows or ['—']


def empty_state_rows(width,budget,caption,message,*,filter_action=False,unavailable=False):
    """Top-aligned, centered card shared by every empty Admin record table.

    Keep the contextual message readable and the existing keyboard actions
    available. An empty successful result is not a service error.
    """
    budget=max(1,budget)
    cw=min(64,width)
    inner=max(1,cw-4)
    def centered(text,tone='muted'):
        return [line(t,cw-2,tone,'center')
                for t in bounded_lines(text,inner,2).splitlines()]
    heading='DATA TIDAK TERSEDIA' if unavailable else 'BELUM ADA DATA'
    tone='warning' if unavailable else 'rule'
    body=centered(message,'warning' if unavailable else 'title')
    if unavailable:
        body+=centered('Coba lagi dengan R, atau kembali.')
    else:
        body+=centered('0 data · '+caption)
    hint='Periksa akses atau koneksi.' if unavailable else 'Ubah filter atau muat ulang.' if filter_action else 'Muat ulang untuk memeriksa data terbaru.'
    card=dashboard_card(heading,[[],*body,[],*centered(hint)],cw,tone=tone)
    # At short heights preserve the message before optional details.
    if len(card)>budget:
        card=dashboard_card(heading,body,cw,tone=tone)
    if len(card)>budget:
        card=dashboard_card(heading,centered(message,'title')[:max(0,budget-3)],cw,tone=tone)
    if len(card)>budget or cw<8 or budget<4:
        card=[line(t,width,'title','center')
              for t in bounded_lines(message,width,min(2,budget)).splitlines()][:budget]
        return card
    left=(width-cw)//2
    right=width-cw-left
    rows=[[('', ' '*left),*row,('', ' '*right)] for row in card]
    # A single breathing line under the section heading when space permits.
    return ([[]] if len(rows)<budget else [])+rows


def field_rows(fields,width,*,full=False):
    rows=[]
    label_width=min(22,max(1,(width-3)//2))
    value_width=max(1,width-label_width-3)
    for label,val in fields:
        values=wrap(val,value_width) if full else [clip(val,value_width)]
        for i,v in enumerate(values):
            rows.append([('', ' '),*line(label if i==0 else '',label_width,'muted'),
                         ('',' '),*line(v,value_width,'title'),('',' ')])
    return rows


def details_pages(sections,width,budget,*,notice='',full=False,paired=False):
    """Cards use SIRASA's 49 + 2 + 49 geometry; long details remain pageable."""
    budget=max(1,budget)
    cols=2 if width>=78 and (not full or paired) else 1
    blocks=[]
    for i in range(0,len(sections),cols):
        group=sections[i:i+cols]
        available=width-CARD_GAP*(len(group)-1)
        widths=[available//len(group)+int(j<available%len(group)) for j in range(len(group))]
        bodies=[field_rows(fields,cw-2,full=full) for (_,fields),cw in zip(group,widths)]
        # Equal card heights align both bottom borders in a two-card row.
        height=max(map(len,bodies))
        cards=[dashboard_card(title,body+[[]]*(height-len(body)),cw)
               for (title,_),body,cw in zip(group,bodies,widths)]
        if max(map(len,cards))<=budget:
            blocks.append(band(cards,widths))
        else:
            for title,fields in group:
                compact=field_rows(fields,width,full=full)
                blocks.extend(_compact_section(title,compact,width,budget))
    if notice:
        notes=[line(t,width-2,'warning','center') for t in wrap(notice,max(1,width-2))[:2]]
        blocks.extend([notes] if len(notes)<=budget else [[row] for row in notes])
    return paginate_blocks(blocks,budget)


def account_sections(item,*,full=False):
    role=item.get('role')
    basic=[('Nama',value(item,'nama_lengkap')),('Username',value(item,'username')),
           ('Role',str(role or '—').upper()),('Email terverifikasi',yes(item.get('email_verified')))]
    if full:
        basic.extend([('ID pengguna',value(item,'id')),('Email',value(item,'email')),
                      ('Tanggal daftar',value(item,'created_at')),('Status',value(item,'status'))])
    if role=='siswa':
        profile=[('Jenjang',value(item,'jenjang')),('Sekolah',value(item,'sekolah')),
                 ('NIS',value(item,'nis','Belum diterbitkan')),('Status','Menunggu ACC' if item.get('status')=='menunggu_konfirmasi' else value(item,'status'))]
        if full:
            profile.extend([('Nomor HP',value(item,'student_no_hp')),('Wali',value(item,'nama_wali'))])
    else:
        profile=[('Keahlian',value(item,'keahlian')),('Kode tutor',value(item,'kode_tutor','Belum diterbitkan')),
                 ('Nomor HP',value(item,'tutor_no_hp')),('Status','Menunggu ACC' if item.get('status')=='menunggu_konfirmasi' else value(item,'status'))]
    sections=[('IDENTITAS AKUN',basic),('PROFIL '+str(role or 'pengguna').upper(),profile)]
    if full:
        sections.append(('KEAMANAN & RIWAYAT',[
            ('Login terakhir',value(item,'last_login')),('Gagal login',value(item,'failed_attempts')),
            ('Terkunci sampai',value(item,'locked_until')),('Wajib ganti sandi',yes(item.get('must_change_password'))),
            ('Disetujui pada',value(item,'approved_at')),('Alasan penolakan',value(item,'reject_reason'))]))
    return sections


def enrollment_sections(item,*,full=False):
    free=item.get('harga_bulanan')==0
    person=[('Nama siswa',value(item,'nama_siswa')),('NIS',value(item,'nis')),
            ('Program',value(item,'nama_program')),('Biaya per bulan',rupiah(item.get('harga_bulanan')))]
    billing=[('Invoice',value(item,'no_invoice','Tanpa tagihan' if free else '—')),
             ('Status tagihan',value(item,'invoice_status','Tidak diperlukan' if free else '—')),
             ('Pembayaran',value(item,'payment_status','Tidak diperlukan' if free else '—')),
             ('Nominal invoice',rupiah(item.get('invoice_jumlah',0) if free else item.get('invoice_jumlah')))]
    if full:
        person.extend([('ID pendaftaran',value(item,'enrollment_id')),('ID siswa',value(item,'student_id')),
                       ('Username',value(item,'username')),('Email',value(item,'email')),
                       ('Kode program',value(item,'kode_program')),('Jenjang',value(item,'jenjang')),
                       ('Tanggal daftar',value(item,'created_at')),('Status',value(item,'status'))])
        billing.append(('Waktu bayar',value(item,'paid_at')))
    return [('SISWA & PROGRAM',person),('TAGIHAN & PEMBAYARAN',billing)]


def table_columns(kind,width):
    """One selection row per record; no duplicate Questionary list."""
    if kind=='akun':
        if width>=72:
            return [('ID',6),('Nama',width-44),('Role',8),('Email',14),('Tanggal',10)]
        return [('ID',6),('Nama',max(1,width-21)),('Role',8)]
    if width>=72:
        return [('ID',6),('Siswa',(width-35)//2),('Program',width-35-(width-35)//2),('Tagihan',13),('Tanggal',10)]
    return [('ID',6),('Siswa',max(1,(width-10)//2)),('Program',max(1,width-10-(width-10)//2))]


def table_row(kind,width,item=None,selected=False):
    cols=table_columns(kind,width)
    if item is None:
        values=[key for key,_ in cols]
    elif kind=='akun':
        values=[value(item,'id'),value(item,'nama_lengkap'),value(item,'role').upper(),
                'Terverifikasi' if item.get('email_verified') else 'Belum',
                (item['created_at'].strftime('%d/%m/%Y') if hasattr(item.get('created_at'),'strftime') else value(item,'created_at')[:10])]
    else:
        values=[value(item,'enrollment_id'),value(item,'nama_siswa'),value(item,'nama_program'),
                'Gratis' if item.get('harga_bulanan')==0 else value(item,'invoice_status').upper(),
                (item['created_at'].strftime('%d/%m/%Y') if hasattr(item.get('created_at'),'strftime') else value(item,'created_at')[:10])]
    tone='class:selected' if selected else 'class:muted' if item is None else 'class:title'
    out=[(tone,'❯ ' if selected else '  ')]
    for i,((_,cw),v) in enumerate(zip(cols,values)):
        if i:
            out.append((tone,' '))
        out.append((tone,pad(v,cw)))
    # Bounds even for exceptionally narrow terminals.
    if sum(get_cwidth(t) for _,t in out)>width:
        return [(tone,pad(''.join(t for _,t in out),width))]
    return out


class ConfirmationWorkspace(AuthWorkspace):
    """Reuse the approved SIRASA auth form, but keep the Admin 100-col header."""
    session_role='admin'

    def __init__(self,nama,*,protect_session=False,allow_pending_student=False,**kwargs):
        self._protect_session=protect_session
        self._allow_pending_student=allow_pending_student
        self._session_gate=None
        self.nama=clean(nama) or 'Admin'
        self.page_index=0
        self.table_active=False
        self.page_active=False
        self.table_data=[]
        self.table_filter=False
        self.table_caption=""
        self.table_empty=""
        self.table_renderer=None
        self.page_renderer=None
        self.refresh_focus=None
        self.live_status=None
        self.live_reselect=False
        self.live_wake=None
        self.realtime=None
        self.live_discard=False
        super().__init__(**kwargs)

        # Refresh only on list pages or dashboards with an explicit refresh action.
        # Never trigger from a form, decision confirmation, or result page.
        refreshable=Condition(lambda: self.mode=='menu' and
            (self.table_active or (self.page_active and (self.live_wake is not None or any(k=='refresh' for k,_ in self.choices)))))
        @self.app.key_bindings.add('r',filter=refreshable)
        @self.app.key_bindings.add('R',filter=refreshable)
        def refresh(event):
            if self.page_active and not self.table_active:
                self.refresh_focus=self.choices[self.index][0]
            if self.live_wake is not None:
                # R means read again in-place. Enter on an explicit refresh
                # menu item still invokes the controller's original action.
                self.live_wake.set()
            else:
                self.finish('refresh')

        @self.app.key_bindings.add('f',filter=Condition(lambda: self.table_active and self.table_filter and self.mode=='menu'))
        @self.app.key_bindings.add('F',filter=Condition(lambda: self.table_active and self.table_filter and self.mode=='menu'))
        def filter_records(event):
            self.finish('filter')

        @self.app.key_bindings.add('pageup',filter=Condition(lambda: self.mode=='menu' and (self.page_active or self.table_active)))
        def prev(event):
            if self.table_active:
                self.index=max(0,self.index-self._table_capacity())
            else:
                self.page_index=max(0,self.page_index-1)

        @self.app.key_bindings.add('pagedown',filter=Condition(lambda: self.mode=='menu' and (self.page_active or self.table_active)))
        def next_page(event):
            if self.table_active:
                self.index=min(len(self.choices)-1,self.index+self._table_capacity())
            else:
                self.page_index=min(len(self._page_rows())-1,self.page_index+1)

    def _admin_width(self):
        return max(8,min(CONTENT_WIDTH,self.app.output.get_size().columns-2))

    def _header_height(self):
        rows=self.app.output.get_size().rows
        return 4 if rows>=18 else 2 if rows>=11 else 1

    def _header(self):
        h=self._header_height()
        width=self._admin_width()
        if h==1:
            return [('class:brand',clip('S I B I M A · '+self.title,width))]
        if h==2:
            return [('class:brand','S I B I M A\n'),('class:title',clip(self.title,width))]
        return [('class:brand','S I B I M A\n'),
                ('class:muted',clip(self.nama+' · Admin',width)+'\n'),
                ('class:rule','─'*width+'\n'),('class:title',clip(self.title,width))]

    def _footer(self):
        if self.mode=='menu' and self.live_status:
            hint=live.footer_hint(self.live_status,self._admin_width(),
                filter_action=self.table_active and self.table_filter,reselect=self.live_reselect)
            return [('class:warning' if self.live_status.startswith('Data ') or self.live_reselect
                     else 'class:muted',hint)]
        if self.mode=='menu' and self.table_active:
            if not self.table_data:
                hint=('F Filter · R Muat ulang · Enter/Esc Kembali' if self.table_filter
                      else 'R Muat ulang · Enter/Esc Kembali')
                if get_cwidth(hint)>self._admin_width():
                    hint='F · R Muat ulang · Esc' if self.table_filter else 'R Muat ulang · Esc'
                return [('class:muted',clip(hint,self._admin_width()))]
            hint=('↑ ↓ Pilih · Enter · PgUp/PgDn · F Filter · R Muat ulang · Esc Kembali' if self.table_filter
                  else '↑ ↓ Pilih · Enter · PgUp/PgDn · R Muat ulang · Esc Kembali')
            if get_cwidth(hint)>self._admin_width():
                hint='↑↓ Enter · F Filter · R Muat ulang · Esc' if self.table_filter else '↑↓ Enter · R Muat ulang · Esc'
            return [('class:muted',clip(hint,self._admin_width()))]
        if self.mode=='menu' and self.page_active:
            prefix='PgUp/PgDn Baca · ' if len(self._page_rows())>1 else ''
            refresh=' · R Muat ulang' if any(k=='refresh' for k,_ in self.choices) else ''
            return [('class:muted',clip(prefix+'↑ ↓ Pilih · Enter'+refresh+' · Esc Kembali',self._admin_width()))]
        return super()._footer()

    def finish(self,value):
        if value=='refresh' and self.live_wake is not None and (self.table_active or not any(k=='refresh' for k,_ in self.choices)):
            self.live_wake.set()
            return
        if self.live_discard and value not in (None,'back','logout','refresh','filter'):
            return
        if self.mode=='menu' and self.table_active and self.live_reselect and value not in (None,'back','refresh','filter'):
            self.live_reselect=False
            self.app.invalidate()
            return
        super().finish(value)

    def _end_session(self,exc):
        # Quit the protected alternate screen, not just the current submenu.
        # The login controller will show the role-neutral session notice.
        if self.app.is_running and not self.app.is_done:
            self.app.exit(exception=exc)

    def _abort_session(self,exc):
        self._end_session(exc)
        # Broad service error handlers must not convert this into an ordinary
        # empty/result card and continue a revoked controller.
        raise asyncio.CancelledError() from None

    async def _guard_result(self,result):
        if self._session_gate is not None and result!='logout':
            try:
                await self._session_gate.verify()
            except session.SessionError as exc:
                self._abort_session(exc)
        return result

    async def busy(self,title,fn,*args):
        guard=self._session_gate
        if guard is None:
            return await super().busy(title,fn,*args)
        def checked_work():
            guard.check()
            try:
                return fn(*args)
            finally:
                # Do not cancel an in-flight write or retry it. Recheck the
                # account only after the original operation has completed.
                guard.check()
        try:
            return await super().busy(title,checked_work)
        except session.SessionError as exc:
            self._abort_session(exc)

    async def form(self,*args,**kwargs):
        return await self._guard_result(await super().form(*args,**kwargs))

    async def menu(self,*args,**kwargs):
        return await self._guard_result(await super().menu(*args,**kwargs))

    def run(self,controller):
        async def scoped(view):
            tasks=[]
            if self._protect_session:
                self._session_gate=SessionGate(self.session_role,
                    allow_pending_student=self._allow_pending_student)
                # Initial verification happens before any controller loads data.
                actual=await self._session_gate.verify()
                if self._allow_pending_student and actual.get('status')=='aktif':
                    self._session_gate=None
                    return 'refresh'
                def approved():
                    # A pending student may continue after Admin approval,
                    # even when ordinary data refresh has been disabled.
                    if self.mode=='menu':
                        super(ConfirmationWorkspace,self).finish('refresh')
                        return True
                    return False
                tasks.append(asyncio.create_task(self._session_gate.watch(
                    busy=lambda:self.mode=='busy',
                    end=self._end_session,approved=approved)))
            # One listener for visible data. Session watchdog is separate and
            # continues on static pages/forms, including manual refresh mode.
            self.realtime=realtime.ChangeSignal()
            if live.enabled():
                tasks.append(asyncio.create_task(realtime.listen_changes(self.realtime)))
            try:
                return await controller(view)
            finally:
                for task in tasks:
                    task.cancel()
                if tasks:
                    await asyncio.gather(*tasks,return_exceptions=True)
                self.realtime=None
                self._session_gate=None
        return super().run(scoped)

    def _refresh_event(self):
        return self.realtime.wake if self.realtime is not None else asyncio.Event()

    async def _watch(self,load,apply,discard):
        # Always one task attached to the current page/table, never to the whole app.
        self.live_status='Auto-refresh aktif'
        self.app.invalidate()
        def active():return self.mode=='menu' and (self.page_active or self.table_active)
        def success(data):
            apply(data)
            self.live_discard=False
            # Student/tutor aggregate reads can legitimately return partial
            # data. Do not advertise that a failed component is fresh.
            partial=(hasattr(data,'sync_ok') and
                any(getattr(data,k,True) is None for k in ('stats','schedules','attendance','grades','unread')))
            self.live_status='Data belum lengkap' if partial else live.status(self.realtime)
            self.app.invalidate()
        def failed(exc):
            if isinstance(exc,session.SessionError) and self._session_gate is not None:
                self._end_session(exc)
                return
            if isinstance(exc,live.AccessChanged):
                super(ConfirmationWorkspace,self).finish(None)
                return
            if isinstance(exc,PermissionError) or isinstance(exc,live.Unavailable) and exc.discard:
                discard()
                self.live_discard=True
                self.live_status='Data tidak tersedia · R/Esc'
            else:
                self.live_status='Data lama · koneksi tertunda'
            self.app.invalidate()
        async def checked_load():
            guard=self._session_gate
            if guard is not None and session.get_user() is not guard.user:
                raise session.SessionRevoked()
            token=live.EXPECTED_SESSION.set(guard.user if guard is not None else None)
            try:
                data=await load()
                if guard is not None and session.get_user() is not guard.user:
                    raise session.SessionRevoked()
                return data
            finally:
                live.EXPECTED_SESSION.reset(token)
        await live.poll(checked_load,success,failed,active,wake=self.live_wake)

    async def live_page(self,title,initial,build,loader,*,default=None,stop_when=None):
        latest=initial
        choices,renderer=build(initial)
        def apply(data):
            nonlocal latest
            if stop_when is not None and stop_when(data):
                super(ConfirmationWorkspace,self).finish('refresh')
                return
            new_choices,new_renderer=build(data)
            if not new_choices:raise live.Unavailable()
            key=self.choices[self.index][0]
            old=(self.choices,self.index,self.page_renderer,self.page_index)
            self.choices=list(new_choices)
            self.index=next((i for i,(k,_) in enumerate(self.choices) if k==key),
                next((i for i,(k,_) in enumerate(self.choices) if k in ('back','logout','refresh')),0))
            self.page_renderer=new_renderer
            try:
                self.page_index=min(self.page_index,len(self._page_rows())-1)
            except Exception:
                self.choices,self.index,self.page_renderer,self.page_index=old
                raise
            latest=data
        def discard():
            # Fail closed for denied reads (e.g. class access revoked); keep navigation out.
            self.choices=[(k,l) for k,l in self.choices if k in ('back','logout','refresh')] or [('back','Kembali')]
            self.index=0
            self.page_index=0
            self.page_renderer=lambda w,b:[empty_state_rows(w,b,'','Data tidak tersedia.',unavailable=True)]
        self.live_wake=self._refresh_event()
        task=asyncio.create_task(self._watch(loader,apply,discard))
        try:
            action=await self.page(title,choices,renderer,default=default)
            return action,latest
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            self.live_status=None
            self.live_wake=None
            self.live_discard=False

    async def live_table(self,title,rows,loader,**kw):
        key=kw['key']
        # Invalid/duplicate IDs cannot be safely reselected; stay manual.
        try:live.valid_rows(rows,key)
        except (KeyError,TypeError,live.Unavailable):
            return await self.record_table(title,rows,**kw)
        empty=kw.get('empty','Tidak ada data.')
        def apply(data):
            data=list(live.valid_rows(data,key))
            self.table_empty=empty
            selected=self.choices[self.index][0]
            old_index=self.index
            choices=[(row[key],'') for row in data] or [('back','Kembali')]
            new_index=next((i for i,(k,_) in enumerate(choices) if k==selected),None)
            if new_index is None and data:
                self.live_reselect=True
            self.choices=choices
            self.index=min(old_index,len(choices)-1) if new_index is None else new_index
            # Update controller snapshot in the same event-loop callback before selection.
            rows[:]=data
            self.table_data=data
        def discard():
            self.table_data=[]
            self.table_empty='Data tidak tersedia. Muat ulang atau kembali.'
            rows[:]=[]
            self.choices=[('back','Kembali')]
            self.index=0
        self.live_wake=self._refresh_event()
        task=asyncio.create_task(self._watch(loader,apply,discard))
        try:
            return await self.record_table(title,rows,**kw)
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            self.live_status=None
            self.live_reselect=False
            self.live_wake=None
            self.live_discard=False

    def _remaining(self):
        return max(1,self.app.output.get_size().rows-self._header_height()-1)

    def _nav_height(self):
        return min(len(self.choices)+int(any(k=='back' for k,_ in self.choices)),max(1,self._remaining()-1))

    def _budget(self):
        return max(0,self._remaining()-self._nav_height())

    def _page_rows(self):
        budget=self._budget()
        if not budget or self.page_renderer is None:
            return [[]]
        pages=self.page_renderer(self._admin_width(),budget)
        if len(pages)>1 and budget>=2:
            pages=self.page_renderer(self._admin_width(),budget-1)
        return pages or [[]]

    def _page_info_rows(self):
        pages=self._page_rows()
        i=min(self.page_index,len(pages)-1)
        rows=list(pages[i])
        h=max(map(len,pages))
        if len(pages)>1 and self._budget()>=2:
            rows.extend([[]]*(h-len(rows)))
            rows.append(line(f'Info {i+1}/{len(pages)} · PgUp/PgDn',self._admin_width(),'muted','center'))
        elif len(pages)>1 and self._budget()==1 and rows:
            marker=clip(f'[{i+1}/{len(pages)}] ',self._admin_width())
            rows=[[( 'class:muted',marker+clip(''.join(t for _,t in rows[0]),max(0,self._admin_width()-get_cwidth(marker))))]]
        return rows

    def _page_nav(self):
        rows,selected=menu_rows(self.choices,self.index,min(MENU_WIDTH,self._admin_width()))
        height=self._nav_height()
        start=max(0,min(selected-height//2,len(rows)-height))
        return fragments(rows[start:start+height])

    async def page(self,title,choices,renderer,*,default=None):
        self.refresh_focus=None
        self.page_index=0
        self.page_renderer=renderer
        self.table_active=False
        self.page_active=True
        self.choices=list(choices)
        self.index=next((i for i,(key,_) in enumerate(self.choices) if key==default),0)
        control=FormattedTextControl(self._page_nav,focusable=True,show_cursor=False)
        body=HSplit([
            Window(FormattedTextControl(lambda:fragments(self._page_info_rows())),
                   height=lambda:Dimension.exact(min(self._budget(),len(self._page_info_rows()))),
                   align=WindowAlign.CENTER,wrap_lines=False),
            Window(control,height=lambda:Dimension.exact(self._nav_height()),
                   align=WindowAlign.CENTER,wrap_lines=False,always_hide_cursor=True),
            Window(height=Dimension(min=0,weight=1)),
        ])
        try:
            return await self._guard_result(await self._prepare('menu',title,body,control))
        finally:
            self.page_active=False

    def _table_capacity(self):
        return max(1,self._remaining()-4)

    def _table_rows(self):
        width=self._admin_width()
        if not self.table_data:
            return empty_state_rows(width,self._remaining(),self.table_caption,
                                    self.table_empty,filter_action=self.table_filter,unavailable=self.live_discard)
        n=len(self.table_data)
        capacity=self._table_capacity()
        start=max(0,min(self.index-capacity//2,n-capacity))
        end=min(n,start+capacity)
        caption=f'{start+1}–{end} dari {n} · {self.table_caption}'
        rows=[line(caption,width,'muted','center'),
              self.table_renderer(width),line('─'*width,width,'rule')]
        rows.extend(self.table_renderer(width,self.table_data[i],i==self.index) for i in range(start,end))
        if len(rows)>self._remaining():
            rows=rows[-self._remaining():]
        return rows

    async def record_table(self,title,items,*,key,renderer,caption='Urutan terbaru',
                           empty='Tidak ada data.',filter_action=False,initial=None):
        """Shared Admin table: one selectable row per record; R and optional F."""
        self.table_data=list(items)
        self.table_active=True
        self.table_filter=filter_action
        self.table_caption=caption
        self.table_empty=empty
        self.table_renderer=renderer
        self.page_active=False
        self.choices=[(row[key],'') for row in items] or [('back','Kembali')]
        self.index=next((i for i,(k,_) in enumerate(self.choices) if k==initial),0)
        control=FormattedTextControl(lambda:fragments(self._table_rows()),focusable=True,show_cursor=False)
        body=HSplit([Window(control,align=WindowAlign.CENTER,wrap_lines=False,
                            height=lambda:Dimension.exact(len(self._table_rows())),
                            always_hide_cursor=True),
                     Window(height=Dimension(min=0,weight=1))])
        try:
            return await self._guard_result(await self._prepare('menu',title,body,control))
        finally:
            self.table_active=False
            self.table_filter=False
            self.table_data=[]
            self.table_renderer=None

    async def table(self,kind,items):
        return await self.record_table('ANTREAN KONFIRMASI '+('AKUN' if kind=='akun' else 'PENDAFTARAN'),
            items,key='id' if kind=='akun' else 'enrollment_id',
            renderer=lambda w,item=None,selected=False:table_row(kind,w,item,selected),
            caption='Urutan terlama',empty='Tidak ada akun menunggu konfirmasi.' if kind=='akun' else 'Tidak ada pendaftaran menunggu konfirmasi.')

    async def result(self,title,message,kind='info'):
        """Shared result card: service text, never an inferred business outcome."""
        message=str(message)
        tone={'success':'success','error':'error','warning':'warning','info':'muted'}.get(kind,'muted')
        while True:
            action=await self.page(title,[('detail','Detail hasil'),('back','Lanjutkan')],
                lambda w,b:result_pages(message,w,b,kind),default='back')
            if action!='detail':
                return
            await self.page('DETAIL HASIL',[('back','Kembali')],
                lambda w,b:paginate_blocks([[line(t,w,tone)] for t in wrap(message,w)],b))


def result_pages(message,width,budget,kind='info'):
    """Compact two-line status card, with the full message on its own page."""
    budget=max(1,budget)
    tone,heading={'success':('success','✓  BERHASIL'),'error':('error','✗  BELUM BERHASIL'),
                  'warning':('warning','!  PERHATIAN')}.get(kind,('muted','INFORMASI'))
    cw=min(width,64)
    parts=bounded_lines(message,max(1,cw-4),2).splitlines() or ['—']
    body=[line(t,cw-2,tone,'center') for t in parts]
    if cw<8 or budget<4:
        return [[line(t,width,tone,'center') for t in parts[:budget]]]
    card=dashboard_card(heading,body,cw,tone='rule' if kind=='info' else tone)
    if len(card)>budget:
        return [[line(t,width,tone,'center') for t in parts[:budget]]]
    left=(width-cw)//2
    rows=[[('', ' '*left),*row,('', ' '*(width-cw-left))] for row in card]
    return [([[]] if len(rows)<budget else [])+rows]


class ConfirmationController:
    """Orchestrate existing services; no repository writes or new business rules."""
    def __init__(self,*,summary,accounts,enrollments,account_detail,student_packages,
                 approve_account,reject_account,approve_enrollment,reject_enrollment,is_admin):
        self.summary=summary
        self.accounts=accounts
        self.enrollments=enrollments
        self.account_detail=account_detail
        self.student_packages=student_packages
        self.approve_account=approve_account
        self.reject_account=reject_account
        self.approve_enrollment=approve_enrollment
        self.reject_enrollment=reject_enrollment
        self.is_admin=is_admin

    async def run(self,view):
        previous=None
        focus='akun'
        while self.is_admin():
            try:
                snapshot=Snapshot(await view.busy('Memuat ringkasan...',self.summary),None)
            except Exception:
                snapshot=Snapshot(None,None)
            changed=changed_metrics(previous,snapshot)
            if snapshot.summary is not None:
                previous=snapshot
            async def reload():
                return Snapshot(await live.admin_read(self.is_admin,self.summary),None)
            current=snapshot
            def build(data):
                nonlocal current
                diff=changed if data is snapshot else changed_metrics(current,data)
                current=data
                return [('akun','Konfirmasi Akun ('+data.value('konfirmasi_akun')+')'),
                    ('program','Konfirmasi Pendaftaran ('+data.value('konfirmasi_pendaftaran')+')'),
                    ('refresh','Muat ulang'),('back','Kembali ke Prioritas')],lambda w,b:priority_pages(
                    data,w,b,diff,confirmation=True)
            action,snapshot=await live.page(view,'PUSAT KONFIRMASI',snapshot,build,reload,default=focus)
            if snapshot.summary is not None:previous=snapshot
            if action in (None,'back'):
                return
            if action in ('akun','program'):
                await self.queue(view,action)
            focus=(getattr(view,'refresh_focus',None) or action) if action=='refresh' else action

    async def queue(self,view,kind):
        loader=self.accounts if kind=='akun' else self.enrollments
        key='id' if kind=='akun' else 'enrollment_id'
        while self.is_admin():
            try:
                records=await view.busy('Memuat antrean...',loader)
                if records is None:
                    raise ValueError('Antrean tidak tersedia')
                if kind=='akun':
                    records=[x for x in records if x.get('role') in ('siswa','tutor')]
                records=sorted(records,key=lambda x:(str(x.get('created_at') or ''),x[key]))
            except Exception:
                await view.result('DATA GAGAL DIMUAT','Antrean gagal dimuat. Periksa koneksi, lalu coba lagi.','error')
                return
            async def reload():
                data=await live.admin_read(self.is_admin,loader)
                if kind=='akun':data=[x for x in data if x.get('role') in ('siswa','tutor')]
                return sorted(data,key=lambda x:(str(x.get('created_at') or ''),x[key]))
            if callable(getattr(view,'live_table',None)) and live.enabled():
                selection=await live.table(view,'ANTREAN KONFIRMASI '+('AKUN' if kind=='akun' else 'PENDAFTARAN'),records,reload,
                    key=key,renderer=lambda w,item=None,selected=False:table_row(kind,w,item,selected),
                    caption='Urutan terlama',empty='Tidak ada akun menunggu konfirmasi.' if kind=='akun' else 'Tidak ada pendaftaran menunggu konfirmasi.')
            else:
                selection=await view.table(kind,records)
            if selection in (None,'back'):
                return
            if selection=='refresh':
                continue
            item=next((row for row in records if row[key]==selection),None)
            if not item:
                continue
            if kind=='akun':
                try:
                    detail=await view.busy('Memuat detail...',self.account_detail,selection)
                except Exception:
                    await view.result('DATA GAGAL DIMUAT','Detail akun gagal dimuat. Coba lagi.','error')
                    continue
                if not detail or detail.get('status')!='menunggu_konfirmasi' or detail.get('role') not in ('siswa','tutor'):
                    await view.result('ANTREAN BERUBAH','Akun tidak lagi menunggu. Daftar akan dimuat ulang.')
                    continue
                item=detail
            await self.detail(view,kind,item)

    async def detail(self,view,kind,item):
        account=kind=='akun'
        role=item.get('role')
        identity=value(item,'nama_lengkap' if account else 'nama_siswa')
        title='DETAIL PENDAFTAR AKUN' if account else 'DETAIL PENDAFTARAN PROGRAM'
        sections=account_sections(item) if account else enrollment_sections(item)
        eligible=not account or bool(item.get('email_verified'))
        impact=('Persetujuan mengaktifkan akun dan menerbitkan '+('NIS.' if role=='siswa' else 'kode tutor.')
                if account else 'Persetujuan mengaktifkan kelas. Program gratis atau tagihan lunas dapat diproses.')
        if not eligible:
            impact='Email belum terverifikasi. Akun belum dapat diproses.'
        selection_id=item['id' if account else 'enrollment_id']
        while self.is_admin():
            choices=([('approve','Setujui Akun' if account else 'Terima Pendaftaran'),
                      ('reject','Tolak Akun' if account else 'Tolak Pendaftaran')] if eligible else [])
            choices.extend([('detail','Detail Lengkap'),('back','Kembali ke antrean')])
            action=await view.page(title,choices,
                                  lambda w,b:details_pages(sections,w,b,notice=impact))
            if action in (None,'back'):
                return
            if action=='detail':
                full=account_sections(item,full=True) if account else enrollment_sections(item,full=True)
                if account and role=='siswa':
                    try:
                        packages=await view.busy('Memuat riwayat program...',self.student_packages,selection_id)
                        programs=[(value(p,'kode_program'),value(p,'nama_program')+' · '+rupiah(p.get('harga_bulanan')))
                                  for p in packages if p.get('status')=='menunggu']
                        full.append(('PROGRAM MENUNGGU',programs or [('Info','Tidak ada program menunggu')]))
                    except Exception:
                        full.append(('PROGRAM MENUNGGU',[('Info','Riwayat gagal dimuat')]))
                await view.page('DETAIL LENGKAP',[('back','Kembali')],
                                lambda w,b:details_pages(full,w,b,full=True))
                continue
            if action not in ('approve','reject') or not eligible:
                continue
            reason=None
            if action=='reject':
                notice=''
                while True:
                    answer=await view.form('ALASAN PENOLAKAN',[Field('reason','Alasan penolakan')],
                                           subtitle=identity,notice=notice,
                                           hint='Alasan wajib diisi.',submit_label='Lanjutkan')
                    if answer is None:
                        break
                    reason=answer.get('reason','').strip()
                    if reason:
                        break
                    notice='Alasan penolakan wajib diisi.'
                if not reason:
                    continue
            if action=='reject':
                impact_reject=('Akun ditolak; paket siswa yang menunggu ikut ditolak.' if account and role=='siswa'
                               else 'Akun ditolak.' if account else 'Pendaftaran ditolak; refund simulasi otomatis jika sudah lunas.')
                explanation=impact_reject
            else:
                explanation=impact
            summary=[('Target',identity),
                     ('Keputusan','Setujui' if action=='approve' else 'Tolak')]
            if reason is not None:
                summary.append(('Alasan',reason))
            decision=await view.page('KONFIRMASI KEPUTUSAN',
                [('confirm','Ya, lanjutkan'),('back','Batal')],
                lambda w,b:details_pages([('RINGKASAN KEPUTUSAN',summary)],w,b,notice=explanation,full=True),
                default='back')
            if decision!='confirm':
                continue
            if not self.is_admin():
                return
            fn=(self.approve_account if action=='approve' else self.reject_account) if account else (
                self.approve_enrollment if action=='approve' else self.reject_enrollment)
            try:
                args=(selection_id,reason) if action=='reject' else (selection_id,)
                ok,message=await view.busy('Memproses keputusan...',fn,*args)
            except Exception:
                # Commit may already have succeeded. Never retry automatically.
                await view.result('HASIL BELUM DAPAT DIPASTIKAN',
                                  'Periksa status terbaru sebelum mengulangi tindakan.','error')
                return
            await view.result('KEPUTUSAN TERSIMPAN' if ok else 'KEPUTUSAN GAGAL',str(message),
                              'success' if ok else 'error')
            return


def build_confirmation_controller():
    """Construct with existing repositories/services, no screen or I/O."""
    from app import session
    from app.repositories import admin_dashboard_repo,user_repo,enrollment_repo,profile_repo
    from app.services import approval_service
    return ConfirmationController(
        summary=admin_dashboard_repo.ringkasan_admin,
        accounts=lambda:user_repo.daftar_by_status('menunggu_konfirmasi'),
        enrollments=enrollment_repo.daftar_menunggu,
        account_detail=profile_repo.detail_pengguna_persetujuan,
        student_packages=enrollment_repo.enrollment_siswa,
        approve_account=approval_service.setujui_akun,reject_account=approval_service.tolak_akun,
        approve_enrollment=approval_service.setujui_enrollment,reject_enrollment=approval_service.tolak_enrollment,
        is_admin=lambda:session.punya_role('admin'))


def menu_konfirmasi():
    """Standalone entry point, retained for compatibility."""
    from app import session
    if not session.punya_role('admin'):
        return
    user=session.get_user() or {}
    ConfirmationWorkspace(user.get('nama_lengkap') or user.get('username') or 'Admin',protect_session=True).run(
        build_confirmation_controller().run)
