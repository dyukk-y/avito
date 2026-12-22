"""Образцы HTML в формате вёрстки Авито (упрощённые)."""
from __future__ import annotations


def card(item_id: str, title: str, price: int | None, desc: str = "", date: str = "5 минут назад",
         slug: str = "iphone", address: str = "Москва, м. Сокол", seller_id: str = "") -> str:
    price_meta = f'<meta itemprop="price" content="{price}"/>' if price is not None else ""
    price_text = f"{price:,} ₽".replace(",", " ") if price is not None else "Цена не указана"
    seller = f'<div class="iva-item-aside"><a href="/user/{seller_id}/profile?src=search">Продавец</a></div>' if seller_id else ""
    return f"""
<div data-marker="item" data-item-id="{item_id}" class="iva-item-root-abc" itemscope>
  <div class="iva-item-content">
    <a data-marker="item-photo" href="/moskva/telefony/{slug}_{item_id}">
      <img src="https://00.img.avito.st/image/1/small_{item_id}.jpg"
           srcset="https://00.img.avito.st/image/1/s_{item_id}.jpg 208w, https://00.img.avito.st/image/1/l_{item_id}.jpg 472w"/>
    </a>
    <div class="iva-item-body">
      <div class="iva-item-titleStep-x1"><a data-marker="item-title" itemprop="url"
           href="/moskva/telefony/{slug}_{item_id}?context=H4sIAAAA&amp;slocation=1" title="{title}">
           <h3 itemprop="name">{title}</h3></a></div>
      <div class="iva-item-priceStep-x2"><p data-marker="item-price">
          <meta itemprop="priceCurrency" content="RUB"/>{price_meta}<span>{price_text}</span></p></div>
      <div class="geo-root-zPwRk"><p><span>{address}</span></p></div>
      <div class="iva-item-descriptionStep-x3"><p>{desc}</p></div>
      <p data-marker="item-date">{date}</p>{seller}
    </div>
  </div>
</div>"""


def search_page(cards: list[str], extra: list[str] | None = None) -> str:
    extra_html = ""
    if extra:
        extra_html = f'<div class="items-extra-abc"><h2>Объявления в других городах</h2>{"".join(extra)}</div>'
    return f"""<!DOCTYPE html><html><head><title>Купить iPhone в Москве</title></head><body>
<div data-marker="catalog-serp">{"".join(cards)}</div>{extra_html}</body></html>"""


ITEM_PAGE = """<!DOCTYPE html><html><head>
<meta property="og:title" content="iPhone 13 128 ГБ"/>
<meta property="og:image" content="https://00.img.avito.st/image/1/big.jpg"/>
</head><body>
<h1 data-marker="item-view/title-info">iPhone 13, 128 ГБ</h1>
<span data-marker="item-view/item-price" content="45000">45 000 ₽</span>
<ul class="params-paramsList-abc">
  <li class="params-paramsList__item"><span>Производитель: </span>Apple</li>
  <li class="params-paramsList__item"><span>Встроенная память: </span>128 ГБ</li>
</ul>
<div data-marker="item-view/item-description"><p>Продаю телефон, пользовался аккуратно.</p><p>Есть коробка.</p></div>
<div itemprop="address"><span>Москва, Ленинградский проспект, 80</span></div>
<span data-marker="item-view/item-date">· 2 часа назад</span>
<div data-marker="seller-info/name">Иван</div>
<div data-marker="seller-info/label">Частное лицо</div>
<span data-marker="seller-info/score">4,9</span>
<div>Авито Доставка от 300 ₽</div>
</body></html>"""

BLOCK_PAGE = """<html><head><title>Доступ ограничен: проблема с IP</title></head>
<body><h2 class="firewall-title">Доступ ограничен: проблема с IP</h2></body></html>"""


def drom_card(item_id: str, title: str, price: int, specs: list[str], city: str = "Москва", date: str = "10 минут назад",
              brand: str = "toyota", model: str = "camry") -> str:
    spec_html = "".join(f'<span data-ftid="bull_description-item">{s}, </span>' for s in specs)
    return f"""
<div data-ftid="bulls-list_bull">
  <a href="https://moscow.drom.ru/{brand}/{model}/{item_id}.html" class="css-xb5nz8">
    <img src="https://s.auto.drom.ru/i24/c/photos/fullsize/{item_id}.jpg"/>
    <div><a data-ftid="bull_title" href="https://moscow.drom.ru/{brand}/{model}/{item_id}.html"><h3>{title}</h3></a></div>
    <div data-ftid="component_inline-bull-description">{spec_html}</div>
    <span data-ftid="bull_price">{price:,} ₽</span>
    <span data-ftid="bull_location">{city}</span>
    <div data-ftid="bull_date">{date}</div>
  </a>
</div>""".replace(",", " ", 0)


def drom_page(cards: list[str]) -> str:
    return f"""<!DOCTYPE html><html><head><title>Продажа Toyota Camry</title></head>
<body><div data-bulletin-list="true">{"".join(cards)}</div></body></html>"""


DROM_ITEM_PAGE = """<!DOCTYPE html><html><head>
<meta property="og:image" content="//s.auto.drom.ru/photo/big.jpg"/>
<script type="application/ld+json">{"@type":"Product","name":"Toyota Camry","offers":{"@type":"Offer","price":"2450000"}}</script>
</head><body>
<h1><span>Продажа Toyota Camry, 2019 год в Москве</span></h1>
<table><tbody>
<tr><th>Двигатель</th><td>бензин, 2.5 л</td></tr>
<tr><th>Мощность</th><td>181 л.с.</td></tr>
<tr><th>Коробка передач</th><td>АКПП</td></tr>
<tr><th>Привод</th><td>передний</td></tr>
<tr><th>Пробег, км</th><td>85 000</td></tr>
<tr><th>Руль</th><td>левый</td></tr>
<tr><th>Город</th><td>Москва</td></tr>
</tbody></table>
<div><span>Дополнительно:</span><span>Один владелец, обслуживание у дилера. Без ДТП.</span></div>
<div>Собственник</div>
</body></html>"""
