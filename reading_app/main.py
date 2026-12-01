"""밑줄로그 — Flet app. All data goes through the server (see api_client.py).

Start: 모임 선택 (choose or create a group). Then tabs for the chosen group:
서재 (this group's books) · 달력 (when 감상평 were written) · 마이 (profile)
Detail screens: 책 상세 → 감상평 작성 / 감상평 상세 (답글)
"""

from __future__ import annotations

import base64
from datetime import date
from pathlib import Path

import flet as ft

import book_search
from activity import commented_books
from api_client import ApiClient, ApiError
from feedback_utils import (
    MAX_BODY,
    area_text,
    build_meta,
    clean_body,
    follow_up_text,
    reply_heading,
    status_text,
)
from classifier.taxonomy import TYPE_KO
from replies_utils import order_replies
from calendar_utils import add_months, group_by_day, month_range_utc, month_weeks, weekday_labels
from theme import (
    R_CARD,
    R_COVER,
    card_style,
    cover_gradient,
    empty_state,
    make_theme,
    pill_button_style,
    section_title,
    soft_shadow,
    style_inputs,
)

QUOTE_MAX_LENGTH = 300
COVER_COLORS = ["#1F6F6B", "#2E4A62", "#7A4E2D", "#5B3A6E", "#3F5E3A", "#8A3B3B"]
COVER_PALETTE = ["#1F6F6B", "#2E4A62", "#7A4E2D", "#5B3A6E", "#3F5E3A", "#8A3B3B", "#B5651D", "#4A4A4A"]
COVER_EMOJIS = ["📚", "🌿", "☕", "🌙", "✏️", "🎯", "🧭", "🎧"]
TABS = [("서재", ft.Icons.MENU_BOOK), ("달력", ft.Icons.CALENDAR_MONTH), ("마이", ft.Icons.PERSON)]


def short_time(iso: str) -> str:
    return iso[:16].replace("T", " ")


def cover_color(title: str) -> str:
    return COVER_COLORS[sum(map(ord, title)) % len(COVER_COLORS)]


def cover_card(book: dict, width: float | None, height: float) -> ft.Container:
    """Generated cover. Groups can carry their own color and emoji; books use the title-based color."""
    title = book.get("title") or book.get("name") or ""
    base = book.get("cover_color") or cover_color(title)
    small = width is not None and width < 80  # thumbnails in lists
    children: list[ft.Control] = []
    if book.get("cover_emoji"):
        children.append(ft.Text(book["cover_emoji"], size=18 if small else 32))
    children.append(
        ft.Text(
            title,
            color=ft.Colors.WHITE,
            weight=ft.FontWeight.W_700,
            size=10 if small else 15,
            max_lines=4,
            overflow=ft.TextOverflow.ELLIPSIS,
        )
    )
    return ft.Container(
        width=width,
        height=height,
        gradient=cover_gradient(base),
        border_radius=8 if small else R_COVER,
        padding=6 if small else 14,
        alignment=ft.Alignment(-1, -1),
        shadow=soft_shadow(),
        content=ft.Column(children, spacing=8, tight=True),
    )


def cover(book: dict, width: float | None, height: float) -> ft.Control:
    """Show a photo by URL (group photo or book cover from the API, not stored locally); else the generated card."""
    url = book.get("cover_image_url") or book.get("thumbnail_url")
    if url:
        return ft.Container(
            width=width,
            height=height,
            border_radius=R_COVER,
            shadow=soft_shadow(),
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=ft.Image(
                src=url,
                width=width,
                height=height,
                fit=ft.BoxFit.COVER,
                error_content=cover_card(book, width, height),
            ),
        )
    return cover_card(book, width, height)


AUTHOR_COLORS = ["#1F8A84", "#D9822B", "#7B5EA7", "#3B82C4", "#C2557B", "#5B9A3C", "#C0483F", "#8A6A3F"]


MEMBER_COLORS: dict[str, str] = {}  # colors chosen in 멤버 보기, for the group that is currently open


def hash_color(user_id: str | None) -> str:
    """Automatic color: stable per person."""
    if not user_id:
        return AUTHOR_COLORS[0]
    return AUTHOR_COLORS[sum(map(ord, str(user_id))) % len(AUTHOR_COLORS)]


def author_color(user_id: str | None) -> str:
    """The color chosen for this member in the current group, else the automatic one."""
    return MEMBER_COLORS.get(str(user_id)) or hash_color(user_id)


def avatar(url: str | None, name: str | None, radius: float = 14) -> ft.CircleAvatar:
    """Profile photo by URL; falls back to the first letter of the nickname."""
    initial = (name or "?")[:1]
    letter = ft.Text(initial, color=ft.Colors.WHITE, size=radius * 0.9, weight=ft.FontWeight.BOLD)
    if url:
        return ft.CircleAvatar(foreground_image_src=url, content=letter, radius=radius, bgcolor=hash_color(name))
    return ft.CircleAvatar(content=letter, radius=radius, bgcolor=hash_color(name))


def quote_block(text: str, max_lines: int | None = None, color: str = ft.Colors.TEAL) -> ft.Container:
    return ft.Container(
        padding=ft.Padding(10, 6, 6, 6),
        border=ft.Border(left=ft.BorderSide(3, color)),
        content=ft.Text(text, italic=True, max_lines=max_lines, overflow=ft.TextOverflow.ELLIPSIS),
    )


def main(page: ft.Page) -> None:
    page.title = "밑줄로그"
    page.theme = make_theme(dark=False)
    page.dark_theme = make_theme(dark=True)
    page.theme_mode = ft.ThemeMode.SYSTEM
    page.padding = 16
    page.window.width = 420
    page.window.height = 860

    state = {"user": None, "group": None}
    try:
        api = ApiClient()
    except ApiError as ex:
        page.controls.append(ft.Text(ex.message, color=ft.Colors.RED, size=16))
        page.update()
        return

    # Shared helpers --------------------------------------------------

    def show(appbar: ft.AppBar | None, body: ft.Control, tab_index: int | None = None) -> None:
        page.appbar = appbar
        page.controls.clear()
        style_inputs(body)
        page.controls.append(body)
        if tab_index is None:
            page.navigation_bar = None
        else:
            page.navigation_bar = ft.NavigationBar(
                selected_index=tab_index,
                destinations=[ft.NavigationBarDestination(icon=icon, label=label) for label, icon in TABS],
                on_change=lambda e: open_tab(e.control.selected_index),
            )
        page.update()

    def show_dialog(dialog: ft.AlertDialog) -> None:
        style_inputs(dialog)
        page.show_dialog(dialog)

    def alert(message: str) -> None:
        show_dialog(
            ft.AlertDialog(
                content=ft.Text(message),
                actions=[ft.TextButton("확인", on_click=lambda e: page.pop_dialog())],
            )
        )

    def call(fn, *args, **kwargs):
        """Run one API call. On a login problem go back to the login screen; otherwise show the message."""
        try:
            return fn(*args, **kwargs)
        except ApiError as ex:
            if ex.status == 401:
                api.logout()
                state["user"] = None
                login_view()
            else:
                alert(ex.message)
            return None

    def open_tab(index: int) -> None:
        [library_view, calendar_view, my_view][index]()

    # Login ------------------------------------------------------------

    def login_view(mode: str = "login") -> None:
        email = ft.TextField(label="이메일", autofocus=True, keyboard_type=ft.KeyboardType.EMAIL)
        password = ft.TextField(label="비밀번호 (8자 이상)", password=True, can_reveal_password=True)
        nickname = ft.TextField(label="닉네임 (가입 때만)", visible=mode == "signup")
        error = ft.Text(color=ft.Colors.RED)

        def submit(e: ft.ControlEvent) -> None:
            address = (email.value or "").strip()
            if "@" not in address or not password.value:
                error.value = "이메일과 비밀번호를 입력해 주세요."
                page.update()
                return
            try:
                if mode == "signup":
                    if not nickname.value or not nickname.value.strip():
                        error.value = "닉네임을 입력해 주세요."
                        page.update()
                        return
                    if len(password.value) < 8:
                        error.value = "비밀번호는 8자 이상이어야 합니다."
                        page.update()
                        return
                    user = api.signup(address, password.value, nickname.value.strip())
                else:
                    user = api.login(address, password.value)
            except ApiError as ex:
                error.value = ex.message
                page.update()
                return
            state["user"] = user
            group_select_view()

        brand = ft.Column(
            [
                ft.Container(
                    width=76,
                    height=76,
                    border_radius=24,
                    gradient=cover_gradient("#1F6F6B"),
                    shadow=soft_shadow(),
                    alignment=ft.Alignment(0, 0),
                    content=ft.Icon(ft.Icons.AUTO_STORIES, size=38, color=ft.Colors.WHITE),
                ),
                ft.Text("밑줄로그", size=30, weight=ft.FontWeight.W_800),
                ft.Text("친구와 함께 책의 감상을 나눠요.", color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=10,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        )
        body = ft.Column(
            [
                ft.Container(height=28),
                brand,
                ft.Container(height=10),
                email,
                password,
                nickname,
                error,
                ft.Row(
                    [
                        ft.FilledButton(
                            "가입하기" if mode == "signup" else "로그인",
                            on_click=submit,
                            expand=True,
                            style=pill_button_style(),
                        )
                    ]
                ),
                ft.Row(
                    [
                        ft.TextButton(
                            "로그인으로 돌아가기" if mode == "signup" else "처음이신가요? 가입하기",
                            on_click=lambda e: login_view("login" if mode == "signup" else "signup"),
                        )
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            ],
            spacing=14,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        show(None, body)

    # Library (서재) -----------------------------------------------------

    def library_view() -> None:
        group = state.get("group")
        if group is None:
            group_select_view()
            return
        books = call(api.my_books, group["id"])
        if books is None:
            return
        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.CHEVRON_LEFT, tooltip="모임 목록", on_click=lambda e: group_select_view()),
            title=ft.Text(group["name"], weight=ft.FontWeight.BOLD, overflow=ft.TextOverflow.ELLIPSIS),
            actions=[
                ft.IconButton(ft.Icons.INFO_OUTLINE, tooltip="모임 정보", on_click=lambda e: group_info_view()),
                ft.IconButton(ft.Icons.ADD, tooltip="책 등록", on_click=lambda e: add_book_view()),
            ],
        )
        if not books:
            body = empty_state(ft.Icons.MENU_BOOK, "아직 등록한 책이 없어요", "오른쪽 위 + 버튼으로 첫 책을 등록해 보세요.")
        else:
            cards = [
                ft.Container(
                    content=ft.Column(
                        [
                            cover(b, width=None, height=172),
                            ft.Text(b["title"], weight=ft.FontWeight.W_700, size=14, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(b.get("author") or "저자 미상", size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1),
                        ],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    ink=True,
                    on_click=lambda e, book=b: book_view(book),
                )
                for b in books
            ]
            body = ft.GridView(
                controls=cards, max_extent=170, spacing=12, run_spacing=16, child_aspect_ratio=0.5, expand=True
            )
        show(appbar, body, tab_index=0)

    # Book add (책 등록) ----------------------------------------------------

    def error_banner() -> tuple[ft.Container, object]:
        """A pink message box (hidden until needed) and the function that shows a message in it."""
        text = ft.Text(color=ft.Colors.ON_ERROR_CONTAINER, expand=True)
        box = ft.Container(
            visible=False,
            padding=12,
            border_radius=12,
            bgcolor=ft.Colors.ERROR_CONTAINER,
            content=ft.Row(
                [ft.Icon(ft.Icons.ERROR_OUTLINE, color=ft.Colors.ON_ERROR_CONTAINER, size=20), text],
                spacing=8,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        def fail(message: str) -> None:
            text.value = message
            box.visible = True
            page.update()

        return box, fail

    def add_book_view() -> None:
        title = ft.TextField(label="책 제목")
        author = ft.TextField(label="저자")
        publisher = ft.TextField(label="출판사")
        pages = ft.TextField(
            hint_text="예: 240",
            keyboard_type=ft.KeyboardType.NUMBER,
            text_size=18,
            text_align=ft.TextAlign.CENTER,
            width=130,
        )
        picked = {"isbn": "", "thumbnail": "", "title": ""}
        error_box, fail = error_banner()
        notice_text = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT, expand=True)
        notice = ft.Row(
            [ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=ft.Colors.ON_SURFACE_VARIANT), notice_text],
            spacing=6,
            visible=False,
        )
        results = ft.Column(spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        selected_slot = ft.Column()
        query = ft.TextField(
            hint_text="책 제목 또는 ISBN",
            prefix_icon=ft.Icons.SEARCH,
            expand=True,
            on_submit=lambda e: run_search(),
        )

        def say(message: str) -> None:
            notice_text.value = message
            notice.visible = bool(message)

        def clear_selection(e: ft.ControlEvent | None = None) -> None:
            picked.update(isbn="", thumbnail="", title="")
            selected_slot.controls.clear()
            page.update()

        def show_selected(info: book_search.BookInfo) -> None:
            meta = " · ".join(p for p in (info.authors, info.publisher) if p) or "정보 없음"
            selected_slot.controls[:] = [
                ft.Container(
                    padding=12,
                    border_radius=R_CARD,
                    bgcolor=ft.Colors.PRIMARY_CONTAINER,
                    border=ft.Border.all(2, ft.Colors.PRIMARY),
                    content=ft.Row(
                        [
                            cover({"title": info.title, "thumbnail_url": info.thumbnail}, width=52, height=74),
                            ft.Column(
                                [
                                    ft.Row(
                                        [
                                            ft.Icon(ft.Icons.CHECK_CIRCLE, size=14, color=ft.Colors.PRIMARY),
                                            ft.Text("선택한 책", size=11, weight=ft.FontWeight.W_700, color=ft.Colors.PRIMARY),
                                        ],
                                        spacing=4,
                                    ),
                                    ft.Text(info.title, weight=ft.FontWeight.W_700, max_lines=2,
                                            overflow=ft.TextOverflow.ELLIPSIS, color=ft.Colors.ON_PRIMARY_CONTAINER),
                                    ft.Text(meta, size=12, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
                                            color=ft.Colors.ON_PRIMARY_CONTAINER),
                                ],
                                spacing=2,
                                expand=True,
                            ),
                            ft.IconButton(ft.Icons.CLOSE, tooltip="선택 취소", on_click=clear_selection),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
            ]

        def pick(info: book_search.BookInfo) -> None:
            title.value = info.title
            author.value = info.authors
            publisher.value = info.publisher
            picked.update(isbn=info.isbn, thumbnail=info.thumbnail, title=info.title)
            results.controls.clear()
            show_selected(info)
            say("")
            error_box.visible = False
            # Fill the page count from Google Books. Only overwrite what is empty or was itself auto-filled.
            found_pages = book_search.fetch_page_count(info.isbn, api.access_token())
            if found_pages and ((pages.value or "").strip() in ("", picked.get("auto_pages", ""))):
                pages.value = str(found_pages)
                picked["auto_pages"] = pages.value
                say("쪽수를 자동으로 채웠어요. 다르면 직접 고쳐 주세요.")
            elif not found_pages and not (pages.value or "").strip():
                say("쪽수 정보를 찾지 못했어요. 직접 입력해 주세요.")
            page.update()
            page.run_task(pages.focus)

        def title_changed(e: ft.ControlEvent) -> None:
            # Editing the title by hand means this is no longer the book that was picked from the search.
            if picked["title"] and (title.value or "").strip() != picked["title"]:
                clear_selection()

        title.on_change = title_changed

        def result_card(info: book_search.BookInfo) -> ft.Control:
            meta = " · ".join(p for p in (info.authors, info.publisher) if p) or "정보 없음"
            return ft.Container(
                padding=10,
                ink=True,
                on_click=lambda e, i=info: pick(i),
                **card_style(),
                content=ft.Row(
                    [
                        cover({"title": info.title, "thumbnail_url": info.thumbnail}, width=48, height=68),
                        ft.Column(
                            [
                                ft.Text(info.title, weight=ft.FontWeight.W_700, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                                ft.Text(meta, size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS),
                            ],
                            spacing=2,
                            expand=True,
                        ),
                        ft.Icon(ft.Icons.CHEVRON_RIGHT, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=12,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        def run_search() -> None:
            error_box.visible = False
            results.controls.clear()
            if not (query.value or "").strip():
                say("검색어를 입력해 주세요.")
                page.update()
                return
            try:
                found = book_search.search_books(query.value or "", api.access_token())
            except book_search.SearchUnavailable as ex:
                say(str(ex))
                page.update()
                return
            if not found:
                say("검색 결과가 없어요. 아래에 직접 입력해 주세요.")
            else:
                say("마음에 드는 책을 눌러 주세요.")
                results.controls.extend(result_card(info) for info in found)
            page.update()

        def save(e: ft.ControlEvent) -> None:
            if not (title.value or "").strip():
                fail("책 제목을 입력해 주세요.")
                return
            try:
                total = int(pages.value) if (pages.value or "").strip() else 0
            except ValueError:
                fail("전체 페이지 수는 숫자로 입력해 주세요.")
                return
            if total <= 0:
                fail("전체 페이지 수는 1 이상이어야 합니다.")
                return
            group = state.get("group")
            if group is None:
                group_select_view()
                return
            created = call(
                api.add_book,
                group_id=group["id"],
                title=title.value.strip(),
                author=(author.value or "").strip(),
                publisher=(publisher.value or "").strip(),
                isbn=picked["isbn"],
                thumbnail_url=picked["thumbnail"],
                total_pages=total,
            )
            if created is not None:
                library_view()

        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.CLOSE, tooltip="닫기", on_click=lambda e: library_view()),
            title=ft.Text("책 등록", weight=ft.FontWeight.BOLD),
        )
        body = ft.Column(
            [
                section_title("1  책 찾기"),
                ft.Row(
                    [query, ft.FilledButton("검색", on_click=lambda e: run_search(), style=pill_button_style())],
                    spacing=8,
                ),
                notice,
                results,
                selected_slot,
                section_title("2  책 정보  (검색이 안 되면 직접 적어 주세요)"),
                title,
                author,
                publisher,
                section_title("3  전체 페이지 수  (필수)"),
                ft.Row(
                    [pages, ft.Text("쪽", size=16, color=ft.Colors.ON_SURFACE_VARIANT)],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                error_box,
                ft.Row(
                    [
                        ft.FilledButton(
                            "책 등록하기",
                            icon=ft.Icons.BOOKMARK_ADD,
                            on_click=save,
                            expand=True,
                            style=pill_button_style(),
                        )
                    ]
                ),
                ft.Container(height=8),
            ],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        show(appbar, body)

    # Book detail (책 상세: my 감상평 on this book) --------------------------

    MEMO_SORTS = [
        ("latest", "최신순"),
        ("oldest", "등록순 (오래된 것부터)"),
        ("page", "페이지순"),
    ]

    def sort_memos(memos: list[dict], how: str) -> list[dict]:
        if how == "oldest":
            return sorted(memos, key=lambda m: (m["created_at"], m["id"]))
        if how == "page":
            return sorted(memos, key=lambda m: (m["page"], m["created_at"]))
        return sorted(memos, key=lambda m: (m["created_at"], m["id"]), reverse=True)  # latest

    def book_view(book: dict) -> None:
        memos = call(api.book_memos, book["id"])
        if memos is None:
            return
        how = state.get("memo_sort", "latest")
        memos = sort_memos(memos, how)

        def change_sort(e: ft.ControlEvent) -> None:
            state["memo_sort"] = e.control.value
            book_view(book)

        sort_box = ft.Dropdown(
            value=how,
            label="정렬",
            width=220,
            options=[ft.dropdown.Option(key=k, text=t) for k, t in MEMO_SORTS],
            on_select=change_sort,
        )
        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda e: library_view()),
            title=ft.Text(book["title"], overflow=ft.TextOverflow.ELLIPSIS),
            actions=[ft.IconButton(ft.Icons.ADD, tooltip="감상평 등록", on_click=lambda e: memo_form_view(book))],
        )
        header = ft.Container(
            padding=16,
            **card_style(),
            content=ft.Row(
                [
                    cover(book, width=92, height=132),
                    ft.Column(
                        [
                            ft.Text(book["title"], size=19, weight=ft.FontWeight.W_800),
                            ft.Text(book.get("author") or "저자 미상", color=ft.Colors.ON_SURFACE_VARIANT),
                            ft.Container(
                                padding=ft.Padding(10, 4, 10, 4),
                                border_radius=20,
                                bgcolor=ft.Colors.PRIMARY_CONTAINER,
                                content=ft.Text(
                                    f"전체 {book['total_pages']}쪽",
                                    size=12,
                                    weight=ft.FontWeight.W_700,
                                    color=ft.Colors.ON_PRIMARY_CONTAINER,
                                ),
                            ),
                        ],
                        spacing=8,
                        expand=True,
                    ),
                ],
                vertical_alignment=ft.CrossAxisAlignment.START,
                spacing=16,
            ),
        )
        if memos:
            memo_list = ft.Column(
                [
                    sort_box,
                    *[memo_item(m, lambda m=m: memo_detail_view(m, lambda: book_view(book))) for m in memos],
                ],
                spacing=12,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        else:
            memo_list = empty_state(
                ft.Icons.EDIT_NOTE, "아직 감상평이 없어요", "오른쪽 위 + 버튼으로 첫 감상을 남겨 보세요.", expand=False
            )
        body = ft.Column([header, memo_list], spacing=16, scroll=ft.ScrollMode.AUTO, expand=True)
        show(appbar, body)

    def memo_item(memo: dict, on_open) -> ft.Container:
        """List item: page and quote only. Tap to open the full 감상평 with replies."""
        color = author_color(memo.get("user_id"))
        children: list[ft.Control] = [ft.Text(f"p.{memo['page']}", weight=ft.FontWeight.BOLD, color=color)]
        if memo.get("quote"):
            children.append(quote_block(memo["quote"], max_lines=3, color=color))
        return ft.Container(
            padding=12,
            border_radius=R_CARD,
            ink=True,
            bgcolor=ft.Colors.SURFACE_CONTAINER_LOW, border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
            content=ft.Column(children, spacing=8),
            on_click=lambda e: on_open(),
        )

    # Memo form (감상평 작성) -------------------------------------------------

    def memo_form_view(book: dict) -> None:
        my_color = author_color(api.user_id)  # the same color my 감상평 get everywhere else

        page_field = ft.TextField(
            hint_text="42",
            keyboard_type=ft.KeyboardType.NUMBER,
            text_size=18,
            text_align=ft.TextAlign.CENTER,
            width=120,
        )
        quote_field = ft.TextField(
            hint_text="마음에 남은 문장을 그대로 적어 보세요",
            multiline=True,
            min_lines=3,
            max_length=QUOTE_MAX_LENGTH,
            text_style=ft.TextStyle(italic=True),
        )
        body_field = ft.TextField(
            hint_text="이 페이지에서 어떤 생각이 들었나요?",
            multiline=True,
            min_lines=7,
        )
        error_box, fail = error_banner()

        def save(e: ft.ControlEvent) -> None:
            raw = (page_field.value or "").strip()
            if not raw:
                fail("페이지 번호를 입력해 주세요.")
                return
            try:
                page_no = int(raw)
            except ValueError:
                fail("페이지 번호는 숫자로 입력해 주세요.")
                return
            if not 1 <= page_no <= book["total_pages"]:
                fail(f"페이지 번호는 1부터 {book['total_pages']} 사이여야 합니다.")
                return
            if not (body_field.value or "").strip():
                fail("감상 내용을 입력해 주세요.")
                return
            group = state.get("group")
            if group is None:
                group_select_view()
                return
            created = call(
                api.add_memo,
                book["id"],
                group["id"],
                page_no,
                body_field.value.strip(),
                (quote_field.value or "").strip() or None,
            )
            if created is not None:
                book_view(book)

        book_card = ft.Container(
            padding=12,
            **card_style(),
            content=ft.Row(
                [
                    cover(book, width=46, height=66),
                    ft.Column(
                        [
                            ft.Text(book["title"], weight=ft.FontWeight.W_700, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text(book.get("author") or "저자 미상", size=12, color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1),
                        ],
                        spacing=2,
                        expand=True,
                    ),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.CLOSE, tooltip="닫기", on_click=lambda e: book_view(book)),
            title=ft.Text("감상평 쓰기", weight=ft.FontWeight.BOLD),
        )
        body = ft.Column(
            [
                book_card,
                section_title("어느 페이지인가요?  (필수)"),
                ft.Row(
                    [
                        ft.Text("p.", size=20, weight=ft.FontWeight.W_800, color=my_color),
                        page_field,
                        ft.Text(f"/ {book['total_pages']}쪽", color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=10,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER,
                ),
                section_title("인상 깊은 문장  (선택)"),
                ft.Container(
                    border=ft.Border(left=ft.BorderSide(4, my_color)),
                    padding=ft.Padding(12, 0, 0, 0),
                    content=quote_field,
                ),
                section_title("나의 감상"),
                body_field,
                error_box,
                ft.Row(
                    [
                        ft.FilledButton(
                            "감상평 남기기",
                            icon=ft.Icons.EDIT_NOTE,
                            on_click=save,
                            expand=True,
                            style=pill_button_style(),
                        )
                    ]
                ),
                ft.Container(height=8),
            ],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        show(appbar, body)

    # Memo detail + replies (감상평 상세) ---------------------------------------

    def memo_detail_view(memo: dict, go_back) -> None:
        replies = call(api.replies, memo["id"])
        if replies is None:
            return
        reply_field = ft.TextField(label="답글 달기", expand=True, multiline=True, min_lines=1, max_lines=4)
        error = ft.Text(color=ft.Colors.RED)

        target: dict = {"id": None, "name": None}  # the reply being answered, if any

        def start_reply(r: dict) -> None:
            target.update(id=r["id"], name=(r.get("author") or {}).get("nickname") or "알 수 없음")
            target_text.value = f"{target['name']}님의 답글에 답글 남기는 중"
            target_row.visible = True
            page.update()
            page.run_task(reply_field.focus)

        def cancel_target(e: ft.ControlEvent | None = None) -> None:
            target.update(id=None, name=None)
            target_row.visible = False
            page.update()

        def send_reply(e: ft.ControlEvent) -> None:
            text = (reply_field.value or "").strip()
            if not text:
                error.value = "답글 내용을 입력해 주세요."
                page.update()
                return
            if call(api.add_reply, memo["id"], text, target["id"]) is not None:
                memo_detail_view(memo, go_back)

        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda e: go_back()),
            title=ft.Text(memo.get("book_title") or "감상평", overflow=ft.TextOverflow.ELLIPSIS),
        )

        info_line = f"p.{memo['page']}  ·  {short_time(memo['created_at'])}"
        if memo.get("author_nickname"):
            info_line = f"{memo['author_nickname']}  ·  {info_line}"
        color = author_color(memo.get("user_id"))
        header: list[ft.Control] = [ft.Text(info_line, size=12, color=color)]
        if memo.get("quote"):
            header.append(quote_block(memo["quote"], color=color))
        header.append(ft.Text(memo["body"], size=16))

        target_text = ft.Text(size=12, color=ft.Colors.PRIMARY, expand=True)
        target_row = ft.Row(
            [
                target_text,
                ft.IconButton(ft.Icons.CLOSE, tooltip="답글 대상 취소", on_click=cancel_target),
            ],
            visible=False,
            spacing=4,
        )

        if replies:
            rows: list[ft.Control] = []
            for r, depth in order_replies(replies):
                author = r.get("author") or {}
                rows.append(
                    ft.Container(
                        margin=ft.Margin(16 * depth, 0, 0, 0),
                        padding=10,
                        border_radius=R_CARD,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                        border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Row(
                            [
                                avatar(author.get("avatar_url"), author.get("nickname")),
                                ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Text(author.get("nickname") or "알 수 없음",
                                                        weight=ft.FontWeight.BOLD, size=13),
                                                ft.Text(short_time(r["created_at"]), size=11,
                                                        color=ft.Colors.ON_SURFACE_VARIANT),
                                            ],
                                            spacing=8,
                                        ),
                                        ft.Text(r["body"]),
                                        ft.TextButton("답글", on_click=lambda e, rr=r: start_reply(rr)),
                                    ],
                                    spacing=2,
                                    expand=True,
                                ),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.START,
                            spacing=10,
                        ),
                    )
                )
            reply_list: ft.Control = ft.Column(rows, spacing=8)
        else:
            reply_list = ft.Text("아직 답글이 없습니다.", color=ft.Colors.ON_SURFACE_VARIANT)

        body = ft.Column(
            [
                ft.Column(header, spacing=10),
                ft.Divider(),
                ft.Text(f"답글 {len(replies)}개", weight=ft.FontWeight.BOLD),
                reply_list,
                ft.Divider(),
                target_row,
                ft.Row(
                    [reply_field, ft.IconButton(ft.Icons.SEND, tooltip="답글 등록", on_click=send_reply)],
                    vertical_alignment=ft.CrossAxisAlignment.END,
                ),
                error,
            ],
            spacing=12,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        show(appbar, body)

    # Cover picker (shared by 모임 만들기 and 모임 정보) -----------------------------

    file_picker = ft.FilePicker()
    page.services.append(file_picker)

    def save_cover(group: dict, picked: dict, name: str | None = None) -> dict | None:
        """Upload a new photo if one was picked, then save name, color, emoji and photo settings."""
        image_url = picked.get("image_url")
        if picked.get("image_path"):
            image_url = call(api.upload_group_cover, group["id"], picked["image_path"])
            if image_url is None:
                return None
        return call(api.update_group_cover, group["id"], picked["color"], picked["emoji"], image_url or "", name)

    def cover_picker(picked: dict) -> ft.Column:
        preview = ft.Container(width=80, height=80, border_radius=8, alignment=ft.Alignment(0, 0))
        status = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        color_row = ft.Row(wrap=True, spacing=8)
        emoji_row = ft.Row(wrap=True, spacing=8)

        def refresh() -> None:
            preview.bgcolor = picked["color"]
            if picked.get("image_path"):
                # Show the chosen file itself, so the user can see the photo was picked.
                mime = "image/png" if picked["image_path"].lower().endswith(".png") else "image/jpeg"
                encoded = base64.b64encode(Path(picked["image_path"]).read_bytes()).decode("ascii")
                preview.content = ft.Image(
                    src=f"data:{mime};base64,{encoded}",
                    width=80, height=80, fit=ft.BoxFit.COVER, border_radius=8,
                )
            elif picked.get("image_url"):
                preview.content = ft.Image(
                    src=picked["image_url"], width=80, height=80, fit=ft.BoxFit.COVER, border_radius=8,
                )
            else:
                preview.content = ft.Text(picked["emoji"], size=36)
            for box in color_row.controls:
                box.border = ft.Border.all(3 if box.data == picked["color"] else 0, ft.Colors.BLACK)
            for chip in emoji_row.controls:
                chip.bgcolor = (
                    ft.Colors.with_opacity(0.15, ft.Colors.TEAL) if chip.data == picked["emoji"] else None
                )
            if picked.get("image_path"):
                status.value = f"새 사진: {Path(picked['image_path']).name}"
            elif picked.get("image_url"):
                status.value = "현재 사진을 쓰고 있어요. 색과 이모지는 사진이 없을 때 쓰입니다."
            else:
                status.value = "사진이 없으면 색과 이모지로 표지를 만듭니다."
            page.update()

        def choose(key: str, value: str):
            def handler(ev: ft.ControlEvent) -> None:
                picked[key] = value
                refresh()
            return handler

        async def choose_photo(ev: ft.ControlEvent) -> None:
            files = await file_picker.pick_files(
                dialog_title="표지 사진 고르기",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["jpg", "jpeg", "png", "webp"],
            )
            if files and files[0].path:
                picked["image_path"] = files[0].path
                refresh()

        def remove_photo(ev: ft.ControlEvent) -> None:
            picked["image_path"] = None
            picked["image_url"] = ""
            refresh()

        for color in COVER_PALETTE:
            color_row.controls.append(
                ft.Container(width=36, height=36, border_radius=18, bgcolor=color, data=color,
                             ink=True, on_click=choose("color", color))
            )
        for emoji in COVER_EMOJIS:
            emoji_row.controls.append(
                ft.Container(content=ft.Text(emoji, size=22), width=44, height=44, border_radius=8,
                             alignment=ft.Alignment(0, 0), data=emoji, ink=True, on_click=choose("emoji", emoji))
            )
        column = ft.Column(
            [
                ft.Row([preview], alignment=ft.MainAxisAlignment.CENTER),
                ft.Row(
                    [
                        ft.IconButton(ft.Icons.ADD_A_PHOTO, tooltip="사진 고르기", icon_color=ft.Colors.PRIMARY, on_click=choose_photo),
                        ft.IconButton(ft.Icons.HIDE_IMAGE, tooltip="사진 빼기", icon_color=ft.Colors.ON_SURFACE_VARIANT, on_click=remove_photo),
                    ],
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
                status,
                ft.Text("색"),
                color_row,
                ft.Text("이모지"),
                emoji_row,
            ],
            tight=True,
            spacing=10,
        )
        refresh()
        return column

    def load_member_colors(group_id: int) -> None:
        rows = call(api.group_members, group_id)
        if rows is None:
            return
        MEMBER_COLORS.clear()
        for m in rows:
            if m.get("color"):
                MEMBER_COLORS[m["id"]] = m["color"]

    # Group select (모임 선택, shown like the 서재 shelf) -----------------------

    def group_select_view() -> None:
        groups = call(api.my_groups)
        if groups is None:
            return

        def open_group(group: dict) -> None:
            state["group"] = group
            load_member_colors(group["id"])
            library_view()

        def open_create_dialog(e: ft.ControlEvent) -> None:
            name = ft.TextField(label="모임 이름", max_length=30, autofocus=True)
            error = ft.Text(color=ft.Colors.RED)
            picked = {"color": COVER_PALETTE[0], "emoji": COVER_EMOJIS[0], "image_path": None, "image_url": ""}

            def create(ev: ft.ControlEvent) -> None:
                value = (name.value or "").strip()
                if not value:
                    error.value = "모임 이름을 입력해 주세요."
                    page.update()
                    return
                created = call(api.create_group, value)
                if created is None:
                    return
                updated = save_cover(created, picked)
                if updated is not None:
                    created = {**created, **updated}
                page.pop_dialog()
                open_group(created)

            show_dialog(
                ft.AlertDialog(
                    title=ft.Text("모임 만들기"),
                    content=ft.Column([name, ft.Text("표지 고르기", weight=ft.FontWeight.BOLD),
                                       cover_picker(picked), error], tight=True, spacing=12, scroll=ft.ScrollMode.AUTO),
                    actions=[
                        ft.TextButton("취소", on_click=lambda ev: page.pop_dialog()),
                        ft.FilledButton("만들기", on_click=create),
                    ],
                )
            )

        def open_join_dialog(e: ft.ControlEvent) -> None:
            code = ft.TextField(label="초대 코드", autofocus=True)
            error = ft.Text(color=ft.Colors.RED)

            def join(ev: ft.ControlEvent) -> None:
                value = (code.value or "").strip()
                if not value:
                    error.value = "초대 코드를 입력해 주세요."
                    page.update()
                    return
                joined = call(api.join_group, value)
                if joined is not None:
                    page.pop_dialog()
                    open_group(joined)

            show_dialog(
                ft.AlertDialog(
                    title=ft.Text("초대 코드로 참여"),
                    content=ft.Column([code, error], tight=True),
                    actions=[
                        ft.TextButton("취소", on_click=lambda ev: page.pop_dialog()),
                        ft.FilledButton("참여", on_click=join),
                    ],
                )
            )

        def open_dialog(title: str, content: ft.Control, actions: list) -> None:
            show_dialog(ft.AlertDialog(title=ft.Text(title), content=content, actions=actions))

        def close_dialog(ev: ft.ControlEvent) -> None:
            page.pop_dialog()

        def menu(group: dict) -> None:
            is_owner = group.get("owner_id") == api.user_id
            options: list[ft.Control] = []
            if is_owner:
                options.append(ft.FilledTonalButton("이름과 표지 편집", icon=ft.Icons.EDIT,
                                                    on_click=lambda e, g=group: (page.pop_dialog(), edit(g))))
            options.append(ft.FilledTonalButton("멤버 추가 (초대 코드)", icon=ft.Icons.GROUP_ADD,
                                                on_click=lambda e, g=group: (page.pop_dialog(), invite(g))))
            options.append(ft.FilledTonalButton("멤버 보기", icon=ft.Icons.PEOPLE,
                                                on_click=lambda e, g=group: (page.pop_dialog(), members(g))))
            if not is_owner:
                options.append(ft.OutlinedButton("모임 나가기", icon=ft.Icons.LOGOUT,
                                                 on_click=lambda e, g=group: (page.pop_dialog(), leave(g))))
            open_dialog(group["name"], ft.Column(options, tight=True, spacing=8),
                        [ft.TextButton("닫기", on_click=close_dialog)])

        def edit(group: dict) -> None:
            name = ft.TextField(label="모임 이름", value=group["name"], max_length=30)
            picked = {
                "color": group.get("cover_color") or COVER_PALETTE[0],
                "emoji": group.get("cover_emoji") or COVER_EMOJIS[0],
                "image_path": None,
                "image_url": group.get("cover_image_url") or "",
            }
            error = ft.Text(color=ft.Colors.RED)

            def save(ev: ft.ControlEvent) -> None:
                value = (name.value or "").strip()
                if not value:
                    error.value = "모임 이름을 입력해 주세요."
                    page.update()
                    return
                updated = save_cover(group, picked, name=value)
                if updated is None:
                    return
                current = state.get("group")
                if current and current.get("id") == group["id"]:
                    state["group"] = {**current, **updated}
                page.pop_dialog()
                group_select_view()

            open_dialog(
                "이름과 표지 편집",
                ft.Column([name, cover_picker(picked), error], tight=True, spacing=12, scroll=ft.ScrollMode.AUTO),
                [ft.TextButton("취소", on_click=close_dialog), ft.FilledButton("저장", on_click=save)],
            )

        def invite(group: dict) -> None:
            result = call(api.create_group_invite, group["id"])
            if result is None:
                return
            open_dialog(
                "멤버 추가",
                ft.Column(
                    [
                        ft.Text("이 코드를 친구에게 보내 주세요. 7일 동안 여러 명이 쓸 수 있어요."),
                        ft.Text(result["code"], selectable=True, weight=ft.FontWeight.BOLD),
                        ft.Text(f"만료: {short_time(result['expires_at'])}", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    tight=True,
                    spacing=8,
                ),
                [ft.TextButton("닫기", on_click=close_dialog)],
            )

        def members(group: dict) -> None:
            rows = call(api.group_members, group["id"])
            if rows is None:
                return
            is_owner = group.get("owner_id") == api.user_id

            def remove(member: dict):
                def handler(ev: ft.ControlEvent) -> None:
                    if call(api.remove_group_member, group["id"], member["id"]) is not None:
                        page.pop_dialog()
                        members(group)
                return handler

            def pick_color(member: dict):
                def handler(ev: ft.ControlEvent) -> None:
                    page.pop_dialog()

                    def choose(color: str):
                        def apply(e2: ft.ControlEvent) -> None:
                            if call(api.set_member_color, group["id"], member["id"], color) is not None:
                                if (state.get("group") or {}).get("id") == group["id"]:
                                    load_member_colors(group["id"])
                                page.pop_dialog()
                                members(group)
                        return apply

                    swatches = ft.Row(
                        [
                            ft.Container(width=40, height=40, border_radius=20, bgcolor=c, ink=True, on_click=choose(c))
                            for c in AUTHOR_COLORS
                        ],
                        wrap=True,
                        spacing=10,
                    )
                    open_dialog(
                        f"{member['nickname']}님의 색",
                        ft.Column([ft.Text("감상평의 줄과 페이지 글씨에 쓰이는 색이에요."), swatches], tight=True, spacing=12),
                        [ft.TextButton("취소", on_click=lambda e2: (page.pop_dialog(), members(group)))],
                    )
                return handler

            items: list[ft.Control] = []
            for m in rows:
                can_edit = is_owner or m["id"] == api.user_id
                current = m.get("color") or hash_color(m["id"])
                swatch = ft.Container(
                    width=28, height=28, border_radius=14, bgcolor=current,
                    ink=can_edit, tooltip="색 바꾸기" if can_edit else None,
                    on_click=pick_color(m) if can_edit else None,
                )
                row_controls: list[ft.Control] = [swatch, ft.Text(m["nickname"], expand=True)]
                if is_owner and m["id"] != api.user_id and m["id"] != group.get("owner_id"):
                    row_controls.append(ft.IconButton(ft.Icons.REMOVE_CIRCLE_OUTLINE, tooltip="제외", on_click=remove(m)))
                items.append(ft.Row(row_controls, vertical_alignment=ft.CrossAxisAlignment.CENTER))
            open_dialog(
                f"멤버 {len(rows)}명",
                ft.Column(
                    [ft.Text("색을 누르면 바꿀 수 있어요. 내 색은 내가, 모든 멤버의 색은 모임 주인이 바꿀 수 있어요.",
                             size=12, color=ft.Colors.ON_SURFACE_VARIANT), *items] if items else [ft.Text("멤버가 없습니다.")],
                    tight=True, scroll=ft.ScrollMode.AUTO, spacing=10,
                ),
                [ft.TextButton("닫기", on_click=close_dialog)],
            )

        def leave(group: dict) -> None:
            def confirm(ev: ft.ControlEvent) -> None:
                if call(api.leave_group, group["id"]) is not None:
                    if (state.get("group") or {}).get("id") == group["id"]:
                        state["group"] = None
                    page.pop_dialog()
                    group_select_view()

            open_dialog(
                "모임 나가기",
                ft.Text(f"'{group['name']}'에서 나갈까요? 내가 쓴 감상평은 모임에 그대로 남아요."),
                [ft.TextButton("취소", on_click=close_dialog), ft.FilledButton("나가기", on_click=confirm)],
            )

        appbar = ft.AppBar(
            title=ft.Text("모임", weight=ft.FontWeight.BOLD),
            actions=[
                ft.IconButton(ft.Icons.LOGIN, tooltip="초대 코드로 참여", on_click=open_join_dialog),
                ft.IconButton(ft.Icons.ADD, tooltip="모임 만들기", on_click=open_create_dialog),
            ],
        )
        if not groups:
            body = empty_state(
                ft.Icons.GROUPS,
                "아직 속한 모임이 없어요",
                "오른쪽 위 + 로 모임을 만들거나, 초대 코드로 참여해 보세요.",
            )
        else:
            cards = [
                ft.GestureDetector(
                    on_secondary_tap=lambda e, group=g: menu(group),
                    content=ft.Container(
                    content=ft.Column(
                        [
                            cover(g, width=None, height=172),
                            ft.Text(g["name"], weight=ft.FontWeight.W_700, size=14, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Text("모임", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=6,
                        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
                    ),
                    ink=True,
                    on_click=lambda e, group=g: open_group(group),
                ),
                )
                for g in groups
            ]
            body = ft.GridView(
                controls=cards, max_extent=170, spacing=12, run_spacing=16, child_aspect_ratio=0.5, expand=True
            )
        show(appbar, body)

    def current_group_name() -> str:
        group = state.get("group") or {}
        return group.get("name", "")

    # Calendar (달력): when the group's 감상평 were written ------------------------

    def calendar_view(fetch: bool = True) -> None:
        group = state.get("group")
        if group is None:
            group_select_view()
            return
        today = date.today()
        cal = state.setdefault("cal", {"year": today.year, "month": today.month, "day": today})
        if fetch or "cal_memos" not in state:
            start, end = month_range_utc(cal["year"], cal["month"])
            memos = call(api.calendar_memos, group["id"], start, end)
            if memos is None:
                return
            state["cal_memos"] = memos
        by_day = group_by_day(state["cal_memos"])

        def go_month(delta: int):
            def handler(e: ft.ControlEvent) -> None:
                cal["year"], cal["month"] = add_months(cal["year"], cal["month"], delta)
                cal["day"] = None
                calendar_view()
            return handler

        def go_today(e: ft.ControlEvent) -> None:
            cal.update(year=today.year, month=today.month, day=today)
            calendar_view()

        def select_day(day: date):
            def handler(e: ft.ControlEvent) -> None:
                cal["day"] = day
                calendar_view(fetch=False)
            return handler

        def number_color(day: date) -> str:
            if day.weekday() == 6:  # Sunday
                return ft.Colors.ERROR
            if day.weekday() == 5:  # Saturday
                return "#3B82C4"
            return ft.Colors.ON_SURFACE

        def day_cell(day: date | None) -> ft.Control:
            if day is None:
                return ft.Container(expand=True, height=60)
            memos_that_day = by_day.get(day, [])
            authors: list[str] = []
            for m in memos_that_day:
                if m.get("user_id") not in authors:
                    authors.append(m.get("user_id"))
            dots: list[ft.Control] = [
                ft.Container(width=7, height=7, border_radius=4, bgcolor=author_color(uid)) for uid in authors[:4]
            ]
            if len(authors) > 4:
                dots.append(ft.Text("+", size=10, color=ft.Colors.ON_SURFACE_VARIANT))
            selected = cal.get("day") == day
            is_today = day == today
            number = ft.Container(
                width=28,
                height=28,
                border_radius=14,
                alignment=ft.Alignment(0, 0),
                bgcolor=ft.Colors.PRIMARY if is_today else None,
                content=ft.Text(
                    str(day.day),
                    size=14,
                    weight=ft.FontWeight.W_700 if (memos_that_day or is_today) else ft.FontWeight.W_400,
                    color=ft.Colors.ON_PRIMARY if is_today else number_color(day),
                ),
            )
            return ft.Container(
                expand=True,
                height=60,
                border_radius=14,
                ink=True,
                on_click=select_day(day),
                bgcolor=ft.Colors.PRIMARY_CONTAINER if selected else None,
                content=ft.Column(
                    [number, ft.Row(dots, alignment=ft.MainAxisAlignment.CENTER, spacing=3, height=8)],
                    spacing=4,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                ),
            )

        header = ft.Row(
            [
                ft.IconButton(ft.Icons.CHEVRON_LEFT, tooltip="이전 달", on_click=go_month(-1)),
                ft.Text(f"{cal['year']}년 {cal['month']}월", size=20, weight=ft.FontWeight.W_800),
                ft.IconButton(ft.Icons.CHEVRON_RIGHT, tooltip="다음 달", on_click=go_month(1)),
                ft.TextButton("오늘", on_click=go_today),
            ],
            alignment=ft.MainAxisAlignment.CENTER,
        )
        weekday_row = ft.Row(
            [
                ft.Container(
                    ft.Text(
                        label,
                        size=12,
                        weight=ft.FontWeight.W_700,
                        color=ft.Colors.ERROR if i == 0 else ("#3B82C4" if i == 6 else ft.Colors.ON_SURFACE_VARIANT),
                    ),
                    expand=True,
                    alignment=ft.Alignment(0, 0),
                )
                for i, label in enumerate(weekday_labels())
            ]
        )
        grid = ft.Column(
            [ft.Row([day_cell(d) for d in week], spacing=2) for week in month_weeks(cal["year"], cal["month"])],
            spacing=2,
        )

        selected_day = cal.get("day")
        if selected_day is None:
            detail: list[ft.Control] = [
                empty_state(ft.Icons.EVENT_NOTE, "날짜를 눌러 보세요", "그날 쓴 감상평이 여기에 보여요.", expand=False)
            ]
        else:
            memos_that_day = by_day.get(selected_day, [])
            weekday = weekday_labels()[(selected_day.weekday() + 1) % 7]
            detail = [
                ft.Text(f"{selected_day.month}월 {selected_day.day}일 ({weekday}) · 감상평 {len(memos_that_day)}개",
                        weight=ft.FontWeight.BOLD)
            ]
            if not memos_that_day:
                detail.append(empty_state(ft.Icons.EVENT_NOTE, "이날 쓴 감상평이 없어요", expand=False))
            for m in memos_that_day:
                color = author_color(m.get("user_id"))
                detail.append(
                    ft.Container(
                        padding=12,
                        border_radius=R_CARD,
                        ink=True,
                        bgcolor=ft.Colors.SURFACE_CONTAINER_LOW, border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
                        content=ft.Column(
                            [
                                ft.Text(m["book_title"], weight=ft.FontWeight.BOLD, max_lines=1),
                                ft.Text(f"{m['author_nickname']}  ·  p.{m['page']}", size=12, color=color),
                                *([quote_block(m["quote"], max_lines=3, color=color)] if m.get("quote") else []),
                            ],
                            spacing=6,
                        ),
                        on_click=lambda e, memo=m: memo_detail_view(memo, lambda: calendar_view(fetch=False)),
                    )
                )

        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.CHEVRON_LEFT, tooltip="모임 목록", on_click=lambda e: group_select_view()),
            title=ft.Text(f"달력 · {current_group_name()}", weight=ft.FontWeight.BOLD, overflow=ft.TextOverflow.ELLIPSIS),
            actions=[ft.IconButton(ft.Icons.INFO_OUTLINE, tooltip="모임 정보", on_click=lambda e: group_info_view())],
        )
        body = ft.Column([header, weekday_row, grid, ft.Divider(), *detail], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True)
        show(appbar, body, tab_index=1)

    # My page (마이) and the lists behind its numbers ----------------------------------

    def enter_group(group_id: int) -> bool:
        """Open a group by id (used when a list item belongs to another group). False if I am not a member."""
        groups = call(api.my_groups)
        if groups is None:
            return False
        for g in groups:
            if g["id"] == group_id:
                state["group"] = g
                load_member_colors(g["id"])
                return True
        alert("이 모임의 멤버가 아니라서 열 수 없어요.")
        return False

    def photo_buttons(on_pick, on_remove) -> ft.Row:
        """Two icon buttons: choose a photo, remove the photo."""
        return ft.Row(
            [
                ft.IconButton(ft.Icons.ADD_A_PHOTO, tooltip="사진 고르기", icon_color=ft.Colors.PRIMARY, on_click=on_pick),
                ft.IconButton(ft.Icons.HIDE_IMAGE, tooltip="사진 빼기", icon_color=ft.Colors.ON_SURFACE_VARIANT, on_click=on_remove),
            ],
            spacing=0,
        )

    def group_chip(name: str) -> ft.Control:
        return ft.Container(
            padding=ft.Padding(8, 2, 8, 2),
            border_radius=10,
            bgcolor=ft.Colors.SECONDARY_CONTAINER,
            content=ft.Text(name or "모임", size=11, weight=ft.FontWeight.W_700, color=ft.Colors.ON_SECONDARY_CONTAINER),
        )

    def menu_row(icon: str, title: str, subtitle: str, go) -> ft.Control:
        return ft.Container(
            padding=ft.Padding(14, 12, 10, 12),
            ink=True,
            on_click=lambda e: go(),
            content=ft.Row(
                [
                    ft.Icon(icon, color=ft.Colors.PRIMARY),
                    ft.Column(
                        [
                            ft.Text(title, weight=ft.FontWeight.W_700),
                            ft.Text(subtitle, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=0,
                        expand=True,
                    ),
                    ft.Icon(ft.Icons.CHEVRON_RIGHT, color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                spacing=12,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
        )

    def list_appbar(title: str) -> ft.AppBar:
        return ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, tooltip="마이로", on_click=lambda e: my_view()),
            title=ft.Text(title, weight=ft.FontWeight.BOLD, overflow=ft.TextOverflow.ELLIPSIS),
        )

    def my_view() -> None:
        me = call(api.me)
        summary = call(api.summary)
        if me is None or summary is None:
            return
        state["user"] = me

        async def choose_avatar(ev: ft.ControlEvent) -> None:
            files = await file_picker.pick_files(
                dialog_title="프로필 사진 고르기",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["jpg", "jpeg", "png", "webp"],
            )
            if files and files[0].path:
                url = call(api.upload_avatar, files[0].path)
                if url is not None and call(api.set_avatar_url, url) is not None:
                    my_view()

        def remove_avatar(ev: ft.ControlEvent) -> None:
            if call(api.set_avatar_url, "") is not None:
                my_view()

        def edit_nickname(e: ft.ControlEvent) -> None:
            field = ft.TextField(label="닉네임", value=me["nickname"], max_length=20, autofocus=True)
            error = ft.Text(color=ft.Colors.ERROR)

            def save(ev: ft.ControlEvent) -> None:
                value = (field.value or "").strip()
                if not value:
                    error.value = "닉네임을 입력해 주세요."
                    page.update()
                    return
                if call(api.update_nickname, value) is not None:
                    page.pop_dialog()
                    my_view()

            show_dialog(
                ft.AlertDialog(
                    title=ft.Text("닉네임 수정"),
                    content=ft.Column([field, error], tight=True, spacing=8),
                    actions=[
                        ft.TextButton("취소", on_click=lambda ev: page.pop_dialog()),
                        ft.FilledButton("저장", on_click=save),
                    ],
                )
            )

        def logout(e: ft.ControlEvent) -> None:
            api.logout()
            state["user"] = None
            state["group"] = None
            login_view()

        pencil = ft.Container(
            width=30,
            height=30,
            border_radius=15,
            bgcolor=ft.Colors.PRIMARY_CONTAINER,
            alignment=ft.Alignment(0, 0),
            ink=True,
            tooltip="닉네임 수정",
            on_click=edit_nickname,
            content=ft.Icon(ft.Icons.EDIT, size=16, color=ft.Colors.ON_PRIMARY_CONTAINER),
        )

        def stat_tile(label: str, count: int, icon: str, go) -> ft.Control:
            return ft.Container(
                expand=True,
                padding=ft.Padding(8, 14, 8, 12),
                ink=True,
                tooltip=f"내 {label} 보기",
                on_click=lambda e: go(),
                **card_style(),
                content=ft.Column(
                    [
                        ft.Icon(icon, size=20, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text(str(count), size=20, weight=ft.FontWeight.W_800, color=ft.Colors.PRIMARY),
                        ft.Text(label, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                    ],
                    spacing=2,
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                ),
            )

        appbar = ft.AppBar(
            title=ft.Text("마이", weight=ft.FontWeight.BOLD),
            actions=[ft.IconButton(ft.Icons.LOGOUT, tooltip="로그아웃", on_click=logout)],
        )
        body = ft.Column(
            [
                ft.Container(
                    padding=16,
                    **card_style(),
                    content=ft.Row(
                        [
                            avatar(me.get("avatar_url"), me["nickname"], radius=36),
                            ft.Column(
                                [
                                    ft.Row(
                                        [ft.Text(me["nickname"], size=20, weight=ft.FontWeight.W_800), pencil],
                                        spacing=8,
                                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                                    ),
                                    ft.Text(me["email"], size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                                    photo_buttons(choose_avatar, remove_avatar),
                                ],
                                spacing=4,
                                expand=True,
                            ),
                        ],
                        spacing=16,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
                section_title("내 활동"),
                ft.Row(
                    [
                        stat_tile("책", summary["books"], ft.Icons.MENU_BOOK, my_books_view),
                        stat_tile("감상평", summary["memos"], ft.Icons.EDIT_NOTE, my_memos_view),
                        stat_tile("답글", summary["replies"], ft.Icons.FORUM, my_replies_view),
                        stat_tile("모임", summary["groups"], ft.Icons.GROUPS, group_select_view),
                    ],
                    spacing=8,
                ),
                ft.Text(
                    "책: 감상평을 단 책 · 감상평·답글: 내가 쓴 글 · 모임: 모임 목록으로",
                    size=11,
                    color=ft.Colors.ON_SURFACE_VARIANT,
                ),
                section_title("문의·제안"),
                ft.Container(
                    **card_style(),
                    content=ft.Column(
                        [
                            menu_row(ft.Icons.SUPPORT_AGENT, "문의하기", "버그 제보, 질문, 기능 제안, 신고", lambda: feedback_form_view("마이")),
                            ft.Divider(height=1, color=ft.Colors.OUTLINE_VARIANT),
                            menu_row(ft.Icons.INBOX, "내 문의", "보낸 글의 처리 상황과 안내", my_feedback_view),
                        ],
                        spacing=0,
                    ),
                ),
            ],
            spacing=14,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        show(appbar, body, tab_index=2)

    def my_books_view() -> None:
        memos = call(api.my_memos)
        if memos is None:
            return
        entries = commented_books(memos)
        appbar = list_appbar(f"감상평을 단 책 {len(entries)}권")

        def open_book(entry: dict):
            def handler(e: ft.ControlEvent) -> None:
                if enter_group(entry["group_id"]):
                    book_view(entry["book"])
            return handler

        if not entries:
            body = empty_state(ft.Icons.MENU_BOOK, "아직 감상평을 단 책이 없어요", "책을 열고 감상평을 남기면 여기에 모여요.")
        else:
            cards = [
                ft.Container(
                    padding=12,
                    ink=True,
                    on_click=open_book(entry),
                    **card_style(),
                    content=ft.Row(
                        [
                            cover(entry["book"], width=56, height=80),
                            ft.Column(
                                [
                                    ft.Text(entry["book"]["title"], weight=ft.FontWeight.W_700, max_lines=2,
                                            overflow=ft.TextOverflow.ELLIPSIS),
                                    ft.Text(entry["book"].get("author") or "저자 미상", size=12,
                                            color=ft.Colors.ON_SURFACE_VARIANT, max_lines=1),
                                    ft.Row(
                                        [
                                            group_chip(entry["group_name"]),
                                            ft.Text(f"내 감상평 {entry['count']}개", size=12, color=ft.Colors.PRIMARY),
                                        ],
                                        spacing=8,
                                    ),
                                ],
                                spacing=4,
                                expand=True,
                            ),
                            ft.Icon(ft.Icons.CHEVRON_RIGHT, color=ft.Colors.ON_SURFACE_VARIANT),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                )
                for entry in entries
            ]
            body = ft.Column(cards, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                             horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        show(appbar, body, tab_index=2)

    def my_memos_view() -> None:
        memos = call(api.my_memos)
        if memos is None:
            return
        appbar = list_appbar(f"내 감상평 {len(memos)}개")
        if not memos:
            body = empty_state(ft.Icons.EDIT_NOTE, "아직 쓴 감상평이 없어요", "책을 열고 첫 감상을 남겨 보세요.")
        else:
            cards = []
            for m in memos:
                color = author_color(m.get("user_id"))
                cards.append(
                    ft.Container(
                        padding=12,
                        ink=True,
                        on_click=lambda e, memo=m: memo_detail_view(memo, my_memos_view),
                        **card_style(),
                        content=ft.Column(
                            [
                                ft.Row(
                                    [
                                        group_chip(m["group_name"]),
                                        ft.Text(m["book_title"], weight=ft.FontWeight.W_700, expand=True, max_lines=1,
                                                overflow=ft.TextOverflow.ELLIPSIS),
                                    ],
                                    spacing=8,
                                ),
                                ft.Text(f"p.{m['page']}  ·  {short_time(m['created_at'])}", size=12, color=color),
                                *([quote_block(m["quote"], max_lines=3, color=color)] if m.get("quote") else []),
                            ],
                            spacing=6,
                        ),
                    )
                )
            body = ft.Column(cards, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                             horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        show(appbar, body, tab_index=2)

    def my_replies_view() -> None:
        replies = call(api.my_replies)
        if replies is None:
            return
        appbar = list_appbar(f"내 답글 {len(replies)}개")

        def open_memo(reply: dict):
            def handler(e: ft.ControlEvent) -> None:
                memo = call(api.get_memo, reply["memo_id"])
                if memo is not None:
                    memo_detail_view(memo, my_replies_view)
            return handler

        if not replies:
            body = empty_state(ft.Icons.FORUM, "아직 쓴 답글이 없어요", "감상평을 열어 답글을 남겨 보세요.")
        else:
            cards = [
                ft.Container(
                    padding=12,
                    ink=True,
                    on_click=open_memo(r),
                    **card_style(),
                    content=ft.Column(
                        [
                            ft.Text(r["body"], max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
                            ft.Row(
                                [
                                    group_chip(r["group_name"]),
                                    ft.Text(
                                        f"{r['book_title']}" + (f" · p.{r['memo_page']}" if r.get("memo_page") else ""),
                                        size=12,
                                        color=ft.Colors.ON_SURFACE_VARIANT,
                                        expand=True,
                                        max_lines=1,
                                        overflow=ft.TextOverflow.ELLIPSIS,
                                    ),
                                    ft.Text(short_time(r["created_at"]), size=11, color=ft.Colors.ON_SURFACE_VARIANT),
                                ],
                                spacing=8,
                            ),
                        ],
                        spacing=8,
                    ),
                )
                for r in replies
            ]
            body = ft.Column(cards, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                             horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        show(appbar, body, tab_index=2)

    # 문의하기: send, my list, detail ----------------------------------------------------

    CHIP_COLORS = {
        "done": (ft.Colors.PRIMARY_CONTAINER, ft.Colors.ON_PRIMARY_CONTAINER),
        "info": (ft.Colors.SECONDARY_CONTAINER, ft.Colors.ON_SECONDARY_CONTAINER),
        "wait": (ft.Colors.SURFACE_CONTAINER_HIGH, ft.Colors.ON_SURFACE_VARIANT),
    }

    def status_chip(row: dict) -> ft.Control:
        label, kind = status_text(row)
        background, foreground = CHIP_COLORS[kind]
        return ft.Container(
            padding=ft.Padding(10, 4, 10, 4),
            border_radius=12,
            bgcolor=background,
            content=ft.Text(label, size=12, weight=ft.FontWeight.W_700, color=foreground),
        )

    def feedback_form_view(screen: str = "마이", prefill: str = "") -> None:
        field = ft.TextField(
            hint_text="어느 화면에서 무엇을 했을 때 어떻게 됐는지 적어 주세요.\n예) 책 등록에서 쪽수를 넣고 등록하기를 눌렀는데 아무 반응이 없어요.",
            multiline=True,
            min_lines=8,
            max_length=MAX_BODY,
            value=prefill,
            autofocus=True,
        )
        error_box, fail = error_banner()
        sending = {"busy": False}

        def send(e: ft.ControlEvent) -> None:
            if sending["busy"]:
                return  # a double tap must not send the message twice
            body, problem = clean_body(field.value)
            if problem:
                fail(problem)
                return
            group = state.get("group")
            sending["busy"] = True
            sent = call(api.submit_feedback, body, build_meta(screen), group["id"] if group else None)
            sending["busy"] = False
            if sent is not None:
                my_feedback_view()
                alert("문의가 접수됐어요. 확인이 끝나면 '내 문의'에서 알려 드릴게요.")

        def tip(icon: str, title: str, text: str) -> ft.Control:
            return ft.Row(
                [
                    ft.Icon(icon, size=20, color=ft.Colors.PRIMARY),
                    ft.Column(
                        [ft.Text(title, size=13, weight=ft.FontWeight.W_700), ft.Text(text, size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
                        spacing=0,
                        expand=True,
                    ),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.START,
            )

        tips = ft.Container(
            padding=14,
            **card_style(),
            content=ft.Column(
                [
                    tip(ft.Icons.BUG_REPORT, "버그 제보", "어느 화면에서, 무엇을 했을 때, 어떻게 보였는지"),
                    tip(ft.Icons.HELP_OUTLINE, "문의", "궁금한 점이나 사용 방법"),
                    tip(ft.Icons.LIGHTBULB_OUTLINE, "기능 제안", "있으면 좋겠다고 생각한 기능"),
                    tip(ft.Icons.FLAG_OUTLINED, "신고", "누구의 어떤 글인지, 왜 신고하는지"),
                ],
                spacing=10,
            ),
        )
        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.CLOSE, tooltip="닫기", on_click=lambda e: my_view()),
            title=ft.Text("문의하기", weight=ft.FontWeight.BOLD),
        )
        body = ft.Column(
            [
                section_title("이런 내용을 보낼 수 있어요"),
                tips,
                section_title("내용"),
                field,
                ft.Row(
                    [
                        ft.Icon(ft.Icons.INFO_OUTLINE, size=14, color=ft.Colors.ON_SURFACE_VARIANT),
                        ft.Text(
                            "함께 전달돼요: 화면 이름, 기기 종류(예: macOS), 앱 버전",
                            size=11,
                            color=ft.Colors.ON_SURFACE_VARIANT,
                            expand=True,
                        ),
                    ],
                    spacing=6,
                ),
                error_box,
                ft.Row(
                    [
                        ft.FilledButton(
                            "보내기",
                            icon=ft.Icons.SEND,
                            on_click=send,
                            expand=True,
                            style=pill_button_style(),
                        )
                    ]
                ),
                ft.Container(height=8),
            ],
            spacing=10,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
        )
        show(appbar, body)

    def my_feedback_view() -> None:
        rows = call(api.my_feedback)
        if rows is None:
            return
        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, tooltip="마이로", on_click=lambda e: my_view()),
            title=ft.Text(f"내 문의 {len(rows)}개", weight=ft.FontWeight.BOLD),
            actions=[ft.IconButton(ft.Icons.ADD, tooltip="문의하기", on_click=lambda e: feedback_form_view("내 문의"))],
        )
        if not rows:
            body = empty_state(
                ft.Icons.SUPPORT_AGENT,
                "보낸 문의가 없어요",
                "불편한 점이나 궁금한 점이 있으면 언제든 보내 주세요.",
            )
        else:
            cards = [
                ft.Container(
                    padding=12,
                    ink=True,
                    on_click=lambda e, r=r: feedback_detail_view(r),
                    **card_style(),
                    content=ft.Column(
                        [
                            ft.Row(
                                [status_chip(r), ft.Text(short_time(r["created_at"]), size=11, color=ft.Colors.ON_SURFACE_VARIANT)],
                                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                            ),
                            ft.Text(r["body"], max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
                            *(
                                [
                                    ft.Row(
                                        [
                                            ft.Icon(ft.Icons.CHAT_BUBBLE_OUTLINE, size=14, color=ft.Colors.PRIMARY),
                                            ft.Text(reply_heading(r) + "이 도착했어요", size=12, color=ft.Colors.PRIMARY),
                                        ],
                                        spacing=6,
                                    )
                                ]
                                if reply_heading(r)
                                else []
                            ),
                        ],
                        spacing=8,
                    ),
                )
                for r in rows
            ]
            body = ft.Column(cards, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                             horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        show(appbar, body, tab_index=2)

    def feedback_detail_view(row: dict) -> None:
        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, tooltip="내 문의로", on_click=lambda e: my_feedback_view()),
            title=ft.Text("문의 내용", weight=ft.FontWeight.BOLD),
        )
        heading = reply_heading(row)
        controls: list[ft.Control] = [
            ft.Row(
                [status_chip(row), ft.Text(short_time(row["created_at"]), size=12, color=ft.Colors.ON_SURFACE_VARIANT)],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            ),
            ft.Container(padding=14, **card_style(), content=ft.Text(row["body"], selectable=True, size=15)),
        ]
        if row.get("status") == "classified" and row.get("answerable") is not False:
            facts = [("유형", TYPE_KO.get(row.get("type"), "기타"))]
            if area_text(row):
                facts.append(("영역", area_text(row)))
            controls.append(
                ft.Row(
                    [
                        ft.Container(
                            padding=ft.Padding(10, 4, 10, 4),
                            border_radius=12,
                            bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
                            content=ft.Text(f"{k}  {v}", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                        )
                        for k, v in facts
                    ],
                    spacing=8,
                )
            )
            if row.get("summary"):
                controls.append(ft.Text(row["summary"], size=13, color=ft.Colors.ON_SURFACE_VARIANT))
        if heading:
            asking = row.get("answerable") is False
            controls.append(
                ft.Container(
                    padding=14,
                    border_radius=R_CARD,
                    bgcolor=ft.Colors.SECONDARY_CONTAINER if asking else ft.Colors.PRIMARY_CONTAINER,
                    content=ft.Column(
                        [
                            ft.Text(
                                heading,
                                size=12,
                                weight=ft.FontWeight.W_700,
                                color=ft.Colors.ON_SECONDARY_CONTAINER if asking else ft.Colors.ON_PRIMARY_CONTAINER,
                            ),
                            ft.Text(
                                row["suggested_reply"],
                                selectable=True,
                                color=ft.Colors.ON_SECONDARY_CONTAINER if asking else ft.Colors.ON_PRIMARY_CONTAINER,
                            ),
                        ],
                        spacing=6,
                    ),
                )
            )
        if row.get("answerable") is False:
            controls.append(
                ft.Row(
                    [
                        ft.FilledButton(
                            "내용 더 알려 주기",
                            icon=ft.Icons.EDIT_NOTE,
                            expand=True,
                            style=pill_button_style(),
                            on_click=lambda e: feedback_form_view("내 문의", follow_up_text(row)),
                        )
                    ]
                )
            )
        elif row.get("status") != "classified":
            controls.append(ft.Text("확인이 끝나면 이 화면에 결과와 안내가 나타나요.", size=12, color=ft.Colors.ON_SURFACE_VARIANT))
        show(
            appbar,
            ft.Column(controls, spacing=12, scroll=ft.ScrollMode.AUTO, expand=True,
                      horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            tab_index=2,
        )

    # Group info (모임 정보): cover, members, invite code ---------------------------

    def group_info_view() -> None:
        group = state.get("group")
        if group is None:
            group_select_view()
            return
        members = call(api.group_members, group["id"])
        if members is None:
            return
        is_owner = group.get("owner_id") == api.user_id
        invite_code = ft.Text(selectable=True, weight=ft.FontWeight.BOLD)
        invite_hint = ft.Text(size=12, color=ft.Colors.ON_SURFACE_VARIANT)
        cover_preview = ft.Container(content=cover(group, width=120, height=120))

        def make_invite(e: ft.ControlEvent) -> None:
            invite = call(api.create_group_invite, group["id"])
            if invite is not None:
                invite_code.value = invite["code"]
                invite_hint.value = f"7일 동안 여러 명이 쓸 수 있어요. 만료: {short_time(invite['expires_at'])}"
                page.update()

        def edit_cover(e: ft.ControlEvent) -> None:
            picked = {"color": group.get("cover_color") or COVER_PALETTE[0],
                      "emoji": group.get("cover_emoji") or COVER_EMOJIS[0],
                      "image_path": None, "image_url": group.get("cover_image_url") or ""}

            def save(ev: ft.ControlEvent) -> None:
                updated = save_cover(group, picked)
                if updated is not None:
                    state["group"] = {**group, **updated}
                    page.pop_dialog()
                    group_info_view()

            show_dialog(
                ft.AlertDialog(
                    title=ft.Text("모임 표지 바꾸기"),
                    content=cover_picker(picked),
                    actions=[
                        ft.TextButton("취소", on_click=lambda ev: page.pop_dialog()),
                        ft.FilledButton("저장", on_click=save),
                    ],
                )
            )

        member_list = (
            ft.Column([ft.Text(f"• {m['nickname']}") for m in members], spacing=4)
            if members
            else ft.Text("아직 멤버가 없습니다.", color=ft.Colors.ON_SURFACE_VARIANT)
        )

        appbar = ft.AppBar(
            leading=ft.IconButton(ft.Icons.ARROW_BACK, on_click=lambda e: library_view()),
            title=ft.Text("모임 정보", weight=ft.FontWeight.BOLD),
        )
        body = ft.Column(
            [
                ft.Row(
                    [
                        cover_preview,
                        ft.Column(
                            [
                                ft.Text(group["name"], size=20, weight=ft.FontWeight.BOLD),
                                ft.Text(f"멤버 {len(members)}명", color=ft.Colors.ON_SURFACE_VARIANT),
                                ft.OutlinedButton("표지 바꾸기", icon=ft.Icons.PALETTE, on_click=edit_cover)
                                if is_owner else ft.Text("표지는 모임을 만든 사람만 바꿀 수 있어요.", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                            ],
                            expand=True,
                        ),
                    ],
                    vertical_alignment=ft.CrossAxisAlignment.START,
                ),
                ft.Text("표지 사진 주소 (확인용)", size=12, color=ft.Colors.ON_SURFACE_VARIANT),
                ft.Text(group.get("cover_image_url") or "(저장된 사진 없음)", size=11, selectable=True),
                ft.Divider(),
                section_title("멤버"),
                member_list,
                ft.Divider(),
                section_title("친구 초대"),
                ft.FilledTonalButton("초대 코드 만들기", icon=ft.Icons.GROUP_ADD, on_click=make_invite),
                invite_code,
                invite_hint,
            ],
            spacing=12,
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        )
        show(appbar, body)

    # Start -----------------------------------------------------------------

    try:
        restored = api.restore_session()
    except ApiError as ex:
        # Supabase unreachable: keep the saved tokens and tell the user.
        login_view()
        alert(ex.message)
        return
    if not restored:
        login_view()
        return
    state["user"] = api.me()
    group_select_view()


if __name__ == "__main__":
    ft.run(main)
