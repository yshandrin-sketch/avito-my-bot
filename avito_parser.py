import requests
from bs4 import BeautifulSoup
from hyper.contrib import HTTP20Adapter


def get_request(url):
    """ Функция делает запрос к url. """
    req = requests.Session()
    req.mount('https://', HTTP20Adapter())
    headers = {
        'User-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/105.0.0.0 Safari/537.36',
    }
    return req.get(url, headers=headers)


def get_data(url, price):
    """ Собственно парсер. Сравнивает полученные данные с имеющимися (в data.txt),
    при наличии новых данных записывает в файл и возвращает их. """

    req = get_request(url)

    soup = BeautifulSoup(req.text, 'lxml')
    scr_list = soup.find_all(
        'div',
        class_='iva-item-root-_lk9K photo-slider-slider-S15A_ iva-item-list-rfgcH iva-item-redesign-rop6P iva-item-responsive-_lbhG items-item-My3ih items-listItem-Gd1jN js-catalog-item-enum'
    )

    try:
        with open('data.txt', 'r', encoding='utf-8') as file:
            data = file.read()
    except OSError:
        data = []
    except Exception as error:
        print(f'Возникла ошибка: {error}')
    new_data = []
    new_data_base = ''

    for item in scr_list:
        price_item = item.find(class_='price-price-JP7qe').find('meta', attrs={"itemprop": "price"}).get('content')
        price_item = int(price_item)
        if price_item <= price:
            # Ссылка на объявление
            url = 'https://www.avito.ru' + item.find(class_='iva-item-sliderLink-uLz1v').get("href")
            
            # Описание
            try:
                description = item.find(
                    class_='iva-item-text-Ge6dR iva-item-description-FDgK4 text-text-LurtD text-size-s-BxGpL'
                ).text
            except AttributeError:
                description = 'Без описания'
            
            # Название/заголовок
            try:
                title = item.find('h3', itemprop='name').text
            except:
                title = description[:50]
            
            # ========== КАРТИНКА ==========
            img_url = None
            try:
                # Ищем тег img
                img_tag = item.find('img')
                if img_tag:
                    img_url = img_tag.get('src')
                    # Если ссылка относительная - добавляем https:
                    if img_url and img_url.startswith('//'):
                        img_url = 'https:' + img_url
                    elif img_url and not img_url.startswith('http'):
                        img_url = 'https://' + img_url.lstrip('/')
                    
                    # Авито часто дает маленькие превью, меняем размер
                    if img_url and 'avatars.mds.yandex.net' in img_url:
                        # Меняем размер на побольше
                        img_url = img_url.replace('size-s', 'size-l').replace('50x50', '200x200')
            except Exception as e:
                print(f"Ошибка с картинкой: {e}")
                img_url = None
            
            if url not in data:
                new_data.append(
                    {
                        "url": url,
                        "price": price_item,
                        "description": description.replace('\n', ' ').encode().decode('utf-8'),
                        "title": title.replace('\n', ' ').encode().decode('utf-8'),
                        "img_url": img_url  # Добавили ссылку на картинку
                    }
                )
                new_data_base += f'[{url}, {price_item}]\n'

    if new_data:
        with open('data.txt', 'a', encoding='utf-8') as file:
            file.write(new_data_base)
        return new_data
    return None