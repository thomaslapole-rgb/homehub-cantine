import argparse, json, re, unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlsplit, unquote
from zoneinfo import ZoneInfo
import pymupdf as fitz, requests
from bs4 import BeautifulSoup

URL='https://pierreetmariecurie-loire.ent.auvergnerhonealpes.fr/bienvenue-au-college-curie/intendance-et-restauration/'
DAYS=['LUNDI','MARDI','MERCREDI','JEUDI','VENDREDI','SAMEDI','DIMANCHE']
HEADER=re.compile(r'('+'|'.join(DAYS)+r')\s+(\d{2})/(\d{2})',re.I)
KEYS=['entree','plat','accompagnement','produit_laitier','dessert']

FIELDS=('entree','plat','accompagnement','produit_laitier','dessert')
def normalize(text):
    return ''.join(c for c in unicodedata.normalize('NFD', text.casefold()) if unicodedata.category(c) != 'Mn')

def is_theme(text):
    return bool(re.fullmatch(r'(?:repas|plat)\s+(?:vegetarien(?:ne)?|(?:de\s+)?noel)', normalize(text).strip()))

def display_case(text):
    return text[:1].upper() + text[1:].lower() if text.isupper() else text

def annotate(meal):
    missing=[k for k in FIELDS if not meal.get(k)]
    optional=meal.get('not_applicable',[])
    missing=[k for k in missing if k not in optional]
    meal['missing_categories']=missing
    meal['status']='unavailable' if not any(meal.get(k) for k in FIELDS) and not meal.get('unclassified') else ('partial' if missing or meal.get('unclassified') else 'complete')
    return meal

def merge(old,new):
    result={k:annotate(dict(v)) for k,v in old.items()}
    for k,v in new.items():
        previous=result.get(k)
        if previous and previous['status']=='complete' and v['status']!='complete':
            print(f'AVERTISSEMENT {k}: ancienne extraction complète conservée')
        else: result[k]=v
    return result

def parse_pdf(data, source):
    meals={}
    with fitz.open(stream=data,filetype='pdf') as doc:
        for p in doc:
            text=p.get_text(); m=re.search(r'SEMAINE\s+(\d+)\s*/\s*(20\d{2})',text,re.I)
            if not m: raise ValueError(f'Semaine/année absente: {source}')
            week,year=map(int,m.groups()); s=p.rect.width/841.89
            lines=[]
            for b in p.get_text('dict',flags=fitz.TEXTFLAGS_TEXT)['blocks']:
                for l in b.get('lines',[]):
                    t=''.join(x['text'] for x in l['spans']).strip(); x,y,x1,y1=l['bbox']
                    if t: lines.append((x/s,y/s,x1/s,t))
            headers=sorted([( (x+x1)/2,y,HEADER.fullmatch(t)) for x,y,x1,t in lines if HEADER.fullmatch(t)])
            if not headers: raise ValueError('Aucune date')
            for i,(cx,hy,h) in enumerate(headers):
                left=(headers[i-1][0]+cx)/2 if i else 0
                right=(headers[i+1][0]+cx)/2 if i+1<len(headers) else 842
                day,d,mo=h.groups(); dt=date.fromisocalendar(year,week,DAYS.index(day.upper())+1)
                if (dt.day,dt.month)!=(int(d),int(mo)): raise ValueError('Date incohérente')
                body=sorted((y,t) for x,y,x1,t in lines if left<=(x+x1)/2<right and hy+25<y<495)
                groups=[]; theme=[]; prev=None; ambiguous=False
                for y,t in body:
                    if is_theme(t) or t.lower().startswith('repas '): theme.append(t); continue
                    if prev is None: groups.append([t])
                    elif y-prev<19: groups[-1][-1]+=' '+t
                    elif t.upper().startswith(('OU ','ET ')): groups[-1].append(t)
                    elif y-prev>=30: groups.append([t])
                    else: groups.append([t]); ambiguous=True
                    prev=y
                optional=[]
                if len(groups)==4 and theme and any('vegetarien' in normalize(t) for t in theme) and groups[2][0].upper().startswith(('FROMAGE','YAOURT')):
                    groups.insert(2,[]); optional=['accompagnement']
                if not ambiguous and len(groups)==5 and groups[3] and groups[3][0].upper().startswith(('FROMAGE','YAOURT')):
                    meal=dict(zip(KEYS,groups)); meal['not_applicable']=optional
                else:
                    print(f'AVERTISSEMENT catégories ambiguës {dt}: {groups}')
                    meal={k:[] for k in KEYS}; meal['unclassified']=[t for group in groups for t in group]
                meal['theme']=' / '.join(display_case(t) for t in theme)
                for key in KEYS + ['unclassified']:
                    if key in meal: meal[key]=[display_case(t) for t in meal[key]]
                meals[dt.isoformat()]=annotate(meal)
    return meals

def fetch():
    s=requests.Session(); s.headers['User-Agent']='HomeHub-Cantine/1.0'
    def get(u):
        r=s.get(u,timeout=40); r.raise_for_status(); return r
    r=get(URL); articles=set()
    for a in BeautifulSoup(r.text,'html.parser').select('a[href]'):
        u=urljoin(r.url,a['href']); label=a.get_text(' ',strip=True).lower()
        if 'menu' in label and ('cantine' in label or 'semaine' in label) and urlsplit(u).netloc==urlsplit(URL).netloc: articles.add(u)
    if not articles: raise RuntimeError('Aucun article menu trouvé')
    for u in sorted(articles):
        try: r=get(u)
        except requests.RequestException as e:
            print(f'AVERTISSEMENT article {u}: {e}'); continue
        links=set()
        for a in BeautifulSoup(r.text,'html.parser').select('a[href]'):
            v=urljoin(r.url,a['href']); label=a.get_text(' ',strip=True).lower(); path=unquote(v).lower()
            if 'lecturefichiergw.do' in path or '.pdf' in path or '.pdf' in label or ('download' in path and ('semaine' in label or 'menu' in label)): links.add(v)
        if not links:
            print(f'AVERTISSEMENT aucune pièce jointe PDF: {u}'); continue
        for v in sorted(links):
            try: pdf=get(v)
            except requests.RequestException as e:
                print(f'AVERTISSEMENT téléchargement {v}: {e}'); continue
            if not pdf.content.startswith(b'%PDF'):
                print(f'AVERTISSEMENT pièce jointe non PDF: {v}'); continue
            yield v,pdf.content

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('pdf',nargs='*'); ap.add_argument('--output',default='menus_college.json'); a=ap.parse_args(); out=Path(a.output)
    now=datetime.now(ZoneInfo('Europe/Paris')); meals={}; sources=[]
    inputs=((Path(p).name,Path(p).read_bytes()) for p in a.pdf) if a.pdf else fetch()
    for source,data in inputs:
        try: parsed=parse_pdf(data,source)
        except Exception as e:
            if a.pdf: raise
            print(f'AVERTISSEMENT extraction {source}: {e}'); continue
        print(f'PDF extrait: {source} ({len(parsed)} menus)')
        for k,v in parsed.items():
            if k in meals and meals[k]!=v: raise ValueError(f'Menus contradictoires {k}')
            meals[k]=v
        sources.append(source)
    if not meals: raise ValueError('Aucun menu extrait')
    if not a.pdf:
        if not any(k >= now.date().isoformat() for k in meals): raise ValueError('Aucun menu actuel ou futur nouvellement extrait; JSON conservé')
        if out.exists(): meals=merge(json.loads(out.read_text(encoding='utf-8')).get('menus',{}),meals)
        meals={k:v for k,v in meals.items() if k >= (now.date()-timedelta(days=7)).isoformat()}
        if not meals: raise ValueError('Aucun menu récent')
    payload={'schema_version':2,'updated_at':now.isoformat(timespec='seconds'),'cutoff_local':'14:00','sources':sources,'menus':dict(sorted(meals.items()))}
    tmp=out.with_suffix('.tmp'); tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); tmp.replace(out); print(f'{len(meals)} menus -> {out}')
if __name__=='__main__': main()
