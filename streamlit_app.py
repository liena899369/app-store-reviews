import io
import streamlit as st

import re, csv, json, time, os, tempfile

from pathlib import Path

from urllib.parse import urlsplit

from urllib.request import urlopen, Request

from urllib.error import HTTPError, URLError

from http.client import HTTPException

from collections import Counter

class StopScan(Exception):
    pass

def fetch(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={'Accept':'application/json'}), timeout=15) as r:
                import gzip
                raw = r.read()
                data = json.loads(gzip.decompress(raw) if raw.startswith(b'\x1f\x8b') else raw)
                if not isinstance(data, dict):
                    raise ValueError('Неожиданный JSON')
                return data
        except HTTPError as exc:
            if exc.code == 403:
                raise StopScan('Apple отклонила запрос (403). Повторите позднее.')
            if exc.code == 429:
                delay = exc.headers.get('Retry-After', '')
                pause = int(delay) if delay.isdigit() else 30 * (attempt + 1)
                if attempt == 2 or pause > 120 or (delay and not delay.isdigit()):
                    raise StopScan('Лимит запросов Apple (429). Повторите позднее.')
                print('Лимит Apple, пауза', pause, 'с')
                time.sleep(pause)
                continue
            if exc.code not in (408, 500, 502, 503, 504) or attempt == 2:
                raise
        except (OSError, HTTPException, ValueError):
            if attempt == 2:
                raise
        time.sleep(2 ** (attempt + 1))

def lookup():
    for cc in countries:
        try:
            data = fetch(f'https://itunes.apple.com/lookup?id={app_id}&country={cc}&entity=software')
            for item in data['results']:
                if str(item.get('trackId')) == app_id and item.get('kind') == 'software' and item.get('trackName'):
                    return item
        except (OSError, HTTPException, ValueError, KeyError, AttributeError, TypeError) as exc:
            print(cc, 'Ошибка Lookup', str(exc)[:120])
        # После нескольких пустых ответов попросим ссылку на рабочую витрину.
        if countries.index(cc) >= 5:
            break
        time.sleep(3.1)
    raise ValueError('Не удалось подтвердить iOS-приложение. Проверьте сеть и ID и страну магазина.')

def label(obj, field):
    return str((obj.get(field) or {}).get('label') or '')

def collect():
    seen, errors, counts = set(), {}, Counter()
    checked = 0
    try:
        for number, cc in enumerate(countries, 1):
            checked = number
            previous = set()
            for page in range(1, PAGES + 1):
                print(f'Витрина {number}/{len(countries)} • {cc.upper()} • стр. {page} • собрано {len(rows)}', end='\r', flush=True)
                time.sleep(0.55)
                try:
                    url = f'https://itunes.apple.com/{cc}/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json'
                    feed = fetch(url)['feed']
                    entries = feed.get('entry') or []
                    if isinstance(entries, dict):
                        entries = [entries]
                    if not isinstance(entries, list):
                        raise ValueError('Неверный формат ленты')
                    if not entries:
                        break
                    keys = set()
                    for e in entries:
                        rating, body = label(e,'im:rating'), label(e,'content')
                        if rating not in '1 2 3 4 5'.split() or not body.strip():
                            continue
                        author = label(e.get('author') or {}, 'name')
                        date, title, version = [label(e,k) for k in ('updated','title','im:version')]
                        key = label(e,'id') or (author,date,rating,title,body,version)
                        keys.add(key)
                        if key in seen:
                            continue
                        seen.add(key)
                        rows.append([app['trackName'], cc.upper(), '', date, rating, title, body, '', author, version,
                                     f'https://apps.apple.com/{cc}/app/id{app_id}', 'Ожидает перевода' if TRANSLATE else 'Перевод выключен',
                                     label(e,'id'), app_id, label(e,'im:voteSum'), url])
                        counts[cc.upper()] += 1
                        if counts[cc.upper()] >= MAX_REVIEWS:
                            break
                    if counts[cc.upper()] >= MAX_REVIEWS:
                        break
                    if not keys:
                        raise ValueError('Нет распознаваемых текстовых отзывов на странице')
                    if keys <= previous:
                        raise ValueError('Повтор страницы')
                    previous.update(keys)
                    if len(entries) < 50 and not any((l.get('attributes') or {}).get('rel')=='next' for l in feed.get('link',[])):
                        break
                except (OSError, HTTPException, ValueError, KeyError, AttributeError, TypeError) as exc:
                    errors[cc] = f'стр. {page} — {str(exc)[:90]}'
                    break
    except (StopScan, KeyboardInterrupt) as exc:
        warnings.append('Сбор прерван. Данные неполные.')
        print('\nСбор прерван.', exc)
    print(f'\nНачата проверка {checked} из {len(countries)} витрин. Уникальных отзывов — {len(rows)}')
    print('Витрины с отзывами —', ', '.join(f'{k} ({v})' for k,v in counts.items()) or 'нет')
    if errors:
        warnings.append('Частичная выборка. '+str(errors))
        print('Ошибки и неполные результаты', errors)
    if not rows:
        print('Нет данных для CSV. Проверьте сообщения выше и повторите позднее.')

from html import escape as esc

from datetime import datetime

from collections import Counter

import re

RULES = [
('Запуск и стабильность','вылет|завис|глюч|лагает|тормоз|баг|сбой|сбои|не открыва|не запуска|не загру|не работа|crash|freez|bug\\b|won.t open|not working|stuck','Проверьте запуск и основные действия на версиях с повторяющимися сбоями. Сохраняйте незавершённую работу.'),
('Вход и аккаунт','парол|аккаунт|авторизац|не могу зайти|войти|регистрац|логин|password|log ?in|sign ?in|account','Пройдите регистрацию, повторный вход и восстановление пароля. Уточните, где теряется доступ.'),
('Оплата и подписка','подписк|платн|оплат|деньг|цен[ауы]|списал|покупк|дорог|subscri|payment|charg|expensive|price|premium|free trial','Сравните обещанные и доступные функции после оплаты. Проверьте, видны ли условия продления и отмены.'),
('Реклама','реклам|\\bads?\\b|advert','Проверьте частоту показов и можно ли завершить основное действие без прерывания.'),
('Звук и речь','микрофон|зву[кч]|озвуч|ауди|произно|не слыш|распозна|audio|sound|microphone|voice|speech','Проверьте доступ к микрофону и воспроизведение звука. Предложите повтор записи и альтернативный ввод.'),
('Прогресс и награды','прогресс|ударн|сери[юяи]|бонус|пазл|наград|балл|стрик|streak|reward|progress','Проверьте сохранение прогресса и начисление наград после обрыва связи.'),
('Интерфейс и управление','интерфейс|кнопк|дизайн|неудоб|анимаци|меню|навигац|interface|button|design|navigation','Проверьте частые действия на маленьком экране. Уберите лишние нажатия.'),
('Помощь пользователям','поддержк|обратн.{1,4}связ|support|customer service','Проверьте отправку обращения и показывайте пользователю статус ответа.'),
('Уведомления','уведомл|напоминан|пуши|notification|reminder','Дайте настроить время и частоту напоминаний.'),
('Обучение и объяснения','объясн|граммат|перевод|правильн.{0,10}ответ|explain|grammar|translation','Проверьте спорные ответы вручную. Покажите пример и объяснение ошибки.'),
('Простота и удобство','\\bудоб|\\bпонятн|легко|прост[оа]|easy|intuitive|convenient','Проверьте, какие действия вызывают затруднения у новичков.'),
('Результат и польза','помог|полез|научил|выучил|подтяну|helpful|useful|learned|improved','Выясните, какой результат ожидал пользователь и на каком шаге его не получил.')]

def report(name,app_id,region,rows,warning=''):
    n=len(rows)
    if not n:
        raise ValueError('Нет текстовых отзывов. Проверьте страну и повторите позже.')
    scores=Counter(int(r[4]) for r in rows)
    avg=sum(k*v for k,v in scores.items())/n
    tags=[set() for r in rows]
    texts=[(r[5]+' '+r[6]).lower().replace('ё','е') for r in rows]
    for title,rx,tip in RULES:
        for j,t in enumerate(texts):
            if re.search(rx,t): tags[j].add(title)
    dates=sorted(r[3][:10] for r in rows if re.fullmatch(r'\d{4}-\d\d-\d\d',r[3][:10]))
    period=dates[0]+' — '+dates[-1] if dates else 'Даты неизвестны'
    def num(x): return f'{x:.1f}'.replace('.',',')
    def bar(title,value,total,color='#127665'):
        p=100*value/total
        return f'<div class="line"><span>{esc(title)}</span><b>{value} · {num(p)}%</b></div><div class="track"><div style="width:{p:.3f}%;background:{color}"></div></div>'
    def review(j):
        r=rows[j]
        return f'<article><small>{r[4]} ★ · {esc(r[3][:10])} · версия {esc(r[9])}</small><h4>{esc(r[5])}</h4><div class="body">{esc(r[6])}</div></article>'
    page="""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Отзывы App Store</title>
<style>body{background:#f2f5f8;color:#193349;font:16px/1.5 system-ui;max-width:900px;margin:0 auto;padding:4%;overflow-wrap:anywhere}h1{font-size:clamp(28px,5vw,46px);line-height:1.1}section,article{background:white;border-radius:16px;padding:4%;margin:16px 0}article{background:#f4f7fa}h2,h4{margin:5px 0}small{color:#486579}.line{display:flex;justify-content:space-between;gap:10px;margin-top:16px}.track{height:9px;border-radius:6px;overflow:hidden;background:#eef1f6}.track div{height:100%}summary{cursor:pointer;color:#006659;padding:9px 0}aside{padding:18px;background:#ffeed5;border-radius:12px}.body{white-space:pre-wrap}b{white-space:nowrap}header{background:#12384b;color:white;border-radius:20px;padding:5%}header b{font-size:23px}header p{color:#bcf3df}</style>"""
    page+=f'<header>APP STORE · {esc(region.upper())} · ID {esc(str(app_id))}<h1>{esc(name)}</h1><p>{period}</p><b>{avg:.2f} / 5</b> &nbsp; Средняя оценка по выборке · {n} отзывов</header>'
    if warning: page+='<aside>'+esc(warning)+'</aside>'
    page+='<section><h2>Распределение оценок</h2>'
    for i in range(5,0,-1):
        page+=bar(str(i)+' ★',scores[i],n,'#127665' if i>=4 else '#c88421' if i==3 else '#bf5148')
    page+=f'</section><section><h2>Что проверить в первую очередь</h2>Поиск по русским и английским словам определил темы в {sum(bool(t) for t in tags)} из {n} отзывов. Оценка и тон текста могут расходиться. Ниже — гипотезы для проверки по примерам.'
    low=[j for j,r in enumerate(rows) if int(r[4])<=3]
    ranked=sorted([(sum(title in tags[j] for j in low),title,tip) for title,rx,tip in RULES],reverse=True)
    tips=[f'<h4>{esc(title)} · {count} из {len(low)} с 1–3 ★</h4>{esc(tip)}' for count,title,tip in ranked if count>=2 and title not in ("Результат и польза","Простота и удобство")][:3]
    page+='<hr>'.join(tips) if tips else '<p>Повторяющихся тем с низкими и средними оценками не найдено. Изучите отдельные примеры перед изменениями.</p>'
    page+='</section>'
    for levels,label,color in [('12','1–2 ★ · Низкие оценки','#bf5148'),('3','3 ★ · Средние оценки','#c88421'),('45','4–5 ★ · Высокие оценки','#127665')]:
        ids=[j for j,r in enumerate(rows) if r[4] in levels]
        page+=f'<section><h2>{label} · {len(ids)}</h2>'
        if not ids:
            page+='В выборке таких отзывов нет.</section>'
            continue
        page+='Доля упоминаний внутри группы. Нажмите на тему, чтобы прочитать отзывы.'
        counts=Counter(t for j in ids for t in sorted(tags[j]))
        for title,count in counts.most_common():
            page+='<details><summary>'+bar(title,count,len(ids),color)+'</summary>'+''.join(review(j) for j in ids if title in tags[j])+'</details>'
        other=[j for j in ids if not tags[j]]
        if other: page+=f'<details><summary>Без распознанной темы · {len(other)}</summary>'+''.join(map(review,other))+'</details>'
        # Поиск повторяющихся сочетаний для любых категорий приложений.
        pairs=Counter()
        for j in ids:
            words=re.findall(r'[a-zа-я]{4,}',texts[j])
            pairs.update(set(zip(words,words[1:])))
        phrases=[esc(a+' '+b)+f' ({v})' for (a,b),v in sorted(pairs.items(),key=lambda x:(-x[1],x[0])) if v>=2 and a!=b][:8]
        if phrases: page+='<p>Повторяющиеся сочетания слов · '+', '.join(phrases)+'</p>'
        page+='</section>'
    return page+'<small>Один отзыв учитывается один раз в каждой теме. Темы могут пересекаться. Словарь не всегда понимает отрицания и контекст. Сочетания слов рассчитаны после исключения коротких слов. Источник — доступные текстовые отзывы Apple, выборка не представляет все оценки магазина.</small></html>'


st.set_page_config(page_title="Отзывы App Store", page_icon="📊", layout="wide")
st.title("Отзывы App Store")
st.write("Соберите свежие текстовые отзывы, изучите оценки и скачайте аналитический отчёт.")
with st.form("settings"):
    APP_ID = st.text_input("ID приложения", "686449807")
    COUNTRY = st.text_input("Страна магазина", "ru", help="Две латинские буквы, например ru, us или gb.")
    PAGES = st.slider("Количество страниц", 1, 10, 10)
    submitted = st.form_submit_button("Собрать и проанализировать", type="primary")

if submitted:
    app_id = APP_ID.strip()
    region = COUNTRY.strip().lower()
    if not re.fullmatch(r"[1-9][0-9]{4,14}", app_id) or not re.fullmatch(r"[a-z]{2}", region):
        st.error("Укажите числовой ID и две латинские буквы страны.")
    else:
        countries = [region]
        MAX_REVIEWS, TRANSLATE = 1000, False
        rows, warnings = [], []
        try:
            with st.spinner("Проверяем приложение и собираем отзывы. Дождитесь завершения."):
                app = lookup()
                collect()
                html = report(app["trackName"], app_id, region, rows, " ".join(warnings))
            st.session_state["result"] = {
                "name": app["trackName"],
                "id": app_id,
                "region": region,
                "rows": rows,
                "html": html,
                "warnings": warnings,
            }
        except (StopScan, OSError, ValueError, HTTPException, KeyError, TypeError) as exc:
            st.error("Не удалось завершить сбор. " + str(exc))

if "result" in st.session_state:
    result = st.session_state["result"]
    data = result["rows"]
    st.header(result["name"])
    st.caption("ID " + result["id"] + " · " + result["region"].upper())
    for warning in result["warnings"]:
        st.warning(warning)
    first, second = st.columns(2)
    first.metric("Текстовых отзывов", len(data))
    second.metric("Средняя оценка выборки", f"{sum(int(r[4]) for r in data) / len(data):.2f} / 5")
    scores = Counter(int(row[4]) for row in data)
    st.subheader("Распределение оценок")
    st.bar_chart([{"Оценка": str(score), "Отзывов": scores[score]} for score in range(1, 6)], x="Оценка", y="Отзывов")
    st.download_button("Скачать аналитический отчёт", result["html"].encode("utf-8"),
                       file_name=f"Report_{result['id']}_{result['region']}.html", mime="text/html", on_click="ignore")
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_ALL)
    writer.writerow(["app_id", "app_name", "country", "rating", "date", "title", "text", "version"])
    writer.writerows([result["id"], r[0], r[1].lower(), r[4], r[3], r[5], r[6], r[9]] for r in data)
    st.download_button("Скачать отзывы CSV", buffer.getvalue().encode("utf-8-sig"),
                       file_name=f"reviews_{result['id']}_{result['region']}.csv", mime="text/csv", on_click="ignore")
    st.caption("Темы в HTML-отчёте определяются по русским и английским ключевым словам. Возможны ошибки контекста. Рекомендации — гипотезы для проверки по исходным отзывам.")
    st.write("Первые десять отзывов")
    st.dataframe([{"Оценка": r[4], "Заголовок": r[5], "Отзыв": r[6]} for r in data[:10]])
st.caption("До десяти страниц одной страны. Доступность и глубина ленты Apple ограничены. Выборка может меняться и не охватывает всю историю приложения.")
