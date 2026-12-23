from aiogram import Router

from . import admin, advice, favorites, home, items, profiles, safety, searches, settings, start, wizard

ROUTERS = (admin.router, start.router, home.router, wizard.router, settings.router, profiles.router, advice.router, searches.router,
           favorites.router, safety.router, items.router)


def build_router() -> Router:
    root = Router(name="root")
    for r in ROUTERS:  # позволяет собрать диспетчер повторно (тесты, перезапуск)
        if r.parent_router is not None:
            r.parent_router.sub_routers.remove(r)
            r._parent_router = None
    # порядок важен: items содержит «ловушку» для любого текста со ссылкой — он последний
    root.include_routers(*ROUTERS)
    return root
