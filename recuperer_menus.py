import argparse, json, re, unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, unquote
from zoneinfo import ZoneInfo
import pymupdf as fitz
import requests
from bs4 import BeautifulSoup

URL = 'https://www.mairie-sorbiers.fr/mon-quotidien/education-enfance-jeunesse/restauration-scolaire/'
TZ = ZoneInfo('Europe/Paris')
KEYS = {'Entrée:':'entree','Plat principal:':'plat','Accompagnement:':'accompagnement','Produits laitiers:':'produit_laitier','Dessert:':'dessert'}
DAYS = ['Lundi','Mardi','Mercredi','Jeudi','Vendredi','Samedi','Dimanche']

FIELDS=('entree','plat','accompagnement','produit_laitier','dessert')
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
    year_match = re.search(r'20\d{2}', unquote(source).split('/')[-1])
    if not year_match: raise ValueError('Année absente du nom du PDF')
    year = int(year_match.group())
    meals = {}
    with fitz.open(stream=data, filetype='pdf') as doc:
        for page in doc:
            # Les quatre colonnes occupent les premiers 624 points sur 842.
            scale = page.rect.width / 841.89
            for i in range(4):
                clip = fitz.Rect((14+i*155.9055)*scale, 50*scale, (156+i*155.9055)*scale, 535*scale)
                lines = []
                for block in page.get_text('dict', clip=clip, flags=fitz.TEXTFLAGS_TEXT)['blocks']:
                    for ln in block.get('lines', []):
                        text = ''.join(sp['text'] for sp in ln['spans'] if sp['size'] < 20*scale).strip()
                        if text: lines.append((ln['bbox'][1], text))
                lines = [t for _,t in sorted(lines)]
                header = next((re.fullmatch(r'(Lundi|Mardi|Mercredi|Jeudi|Vendredi)\s+(\d{2})/(\d{2})',s) for s in lines if re.fullmatch(r'(Lundi|Mardi|Mercredi|Jeudi|Vendredi)\s+(\d{2})/(\d{2})',s)),None)
                if not header: continue
                day, d, m = header.groups()
                candidates = [date(y,int(m),int(d)) for y in (year,year+1,year-1)]
                dt = next((x for x in candidates if DAYS[x.weekday()]==day),None)
                if dt is None: raise ValueError('Date incohérente')
                meal = {k:[] for k in KEYS.values()}; key=None
                for line in lines:
                    if line in KEYS: key=KEYS[line]
                    elif key and line.startswith('- '): meal[key].append(line[2:])
                    elif key and meal[key] and not re.fullmatch(r'[\d\s]+',line): meal[key][-1]+=' '+line
                if not all(meal.values()):
                    print(f'AVERTISSEMENT menu incomplet {dt}: {source}')
                meals[dt.isoformat()] = annotate(meal)
    return meals

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('pdf',nargs='*'); ap.add_argument('--output',default='menus_ecole.json'); args=ap.parse_args()
    out=Path(args.output); now=datetime.now(TZ); meals={}; sources=[]
    if args.pdf:
        inputs=[(Path(p).name,Path(p).read_bytes()) for p in args.pdf]
    else:
        session=requests.Session(); session.headers['User-Agent']='HomeHub-Cantine/1.0 (daily public menu retrieval)'
        r=session.get(URL,timeout=30); r.raise_for_status()
        links=set()
        for a in BeautifulSoup(r.text,'html.parser').select('a[href]'):
            u=urljoin(URL,a['href']); name=unquote(u).lower()
            if '.pdf' in name and 'menu' in name and 'scolaire' in name: links.add(u)
        if not links: raise RuntimeError('Aucun PDF scolaire trouvé : ancien JSON conservé')
        inputs=[]
        for u in sorted(links):
            try:
                r=session.get(u,timeout=40); r.raise_for_status(); inputs.append((u,r.content))
            except requests.RequestException as e:
                print(f'AVERTISSEMENT téléchargement {u}: {e}')
    for source,data in inputs:
        try: parsed=parse_pdf(data,source)
        except Exception as e:
            if args.pdf: raise
            print(f'AVERTISSEMENT extraction {source}: {e}'); continue
        print(f'PDF extrait: {source} ({len(parsed)} menus)')
        for k,v in parsed.items():
            if k in meals and meals[k]!=v: raise ValueError(f'Menus contradictoires : {k}')
            meals[k]=v
        sources.append(source)
    if not meals: raise RuntimeError('Aucun menu extrait')
    if not args.pdf:
        if not any(k >= now.date().isoformat() for k in meals): raise RuntimeError('Aucun menu actuel ou futur nouvellement extrait; JSON conservé')
        if out.exists():
            old=json.loads(out.read_text(encoding='utf-8')); meals=merge(old.get('menus',{}),meals)
        meals={k:v for k,v in meals.items() if k >= (now.date()-timedelta(days=7)).isoformat()}
        if not meals: raise RuntimeError('Aucun menu récent')
    payload={'schema_version':2,'updated_at':now.isoformat(timespec='seconds'),'cutoff_local':'14:00','sources':sources,'menus':dict(sorted(meals.items()))}
    tmp=out.with_suffix('.tmp'); tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); tmp.replace(out)
    print(f'{len(meals)} menus -> {out}')
if __name__=='__main__': main()
