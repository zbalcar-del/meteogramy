"""Aktualizuje data předpovědi a stránky webu na hostingu. Přístupy čte z prostředí GitHub Actions.

Plánovaný běh (každou hodinu; cron GitHubu nebo externí repository_dispatch) nahraje nový běh modelu a s ním přegenerované stránky stanic.
Push nebo ruční spuštění navíc nasadí statické soubory z web/ a stránky vygeneruje vždy.
Města (/mesta/, zapíná METEOGRAMY_MESTA=1) se publikují až nakonec, aby nezdržela ani neohrozila horskou část.
"""

import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import time

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / 'web'
DATA = WEB / 'data'
SITE = ROOT / 'build' / 'site'
# z web/ se nenahrávají data (řeší publish), počty návštěv ani šablona index.html (nahrazuje ji vygenerovaná)
SKIP = ('data/', 'api/stats/')
# otisky nahraných souborů na hostingu; nahrává se jen to, co se od minula změnilo
MANIFEST = '.deploy-manifest.json'
RUN = re.compile(r'20\d{8}')
# pauzy mezi pokusy o připojení k hostingu v sekundách; delší výpadek řeší
# další pokus na jiném stroji (viz update-data.yml)
CONNECT_WAITS = (20, 60)


def read_runs(raw, key='runs'):
    """Seznam běhů z index.json; key='mesta' jsou běhy, které mají publikovaná i města (klíč může chybět)."""
    doc = json.loads(raw)
    runs = doc.get('mesta', []) if key == 'mesta' else doc[key]
    if not isinstance(runs, list) or any(not isinstance(run, str) or not RUN.fullmatch(run) for run in runs):
        raise ValueError('Neplatný seznam běhů modelu.')
    return runs


def remote_runs(sftp):
    """Seznam publikovaných běhů z hostingu (surový obsah index.json a běhy)."""
    with sftp.open('index.json', 'rb') as source:
        raw = source.read()
    return raw, read_runs(raw)


def restore(sftp):
    """Obnoví seznam míst a souhrn publikovaných běhů. Potřeba jen před publikací nového běhu: fetch z nich
    skládá seznam běhů pro výběr na webu a nestahuje znovu stejné GRIB soubory. Časové řady míst ze starších
    běhů čte jen prohlížeč přímo z hostingu, proto se nestahují (dříve stovky souborů na běh a desítky minut)."""
    DATA.mkdir(parents=True, exist_ok=True)
    raw, runs = remote_runs(sftp)
    for run in runs:
        dest = DATA / run
        dest.mkdir(exist_ok=True)
        try:
            for name in ('index.json', 'summary.json'):
                sftp.get(f'{run}/{name}', str(dest / name))
        except OSError as error:
            raise RuntimeError(f'Neúplná publikovaná data běhu {run}.') from error
    (DATA / 'index.json').write_bytes(raw)
    return runs


def restore_latest(sftp, raw, runs):
    """Pro samotné nasazení webu stačí z posledního běhu seznam stanic a souhrn (čte je build_pages)."""
    if not runs:
        raise RuntimeError('Na hostingu není žádný publikovaný běh.')
    dest = DATA / runs[0]
    dest.mkdir(parents=True, exist_ok=True)
    for name in ('index.json', 'summary.json'):
        sftp.get(f'{runs[0]}/{name}', str(dest / name))
    (DATA / 'index.json').write_bytes(raw)


def make_dir(sftp, path):
    try:
        sftp.mkdir(path)
    except OSError:
        # Adresář mohl zůstat po přerušeném přenosu. Soubory znovu přepíšeme.
        if not stat.S_ISDIR(sftp.stat(path).st_mode):
            raise


def switch_index(sftp, runs, city_runs):
    """Atomicky přepne veřejný seznam běhů; města jen u běhů, které je na hostingu opravdu mají."""
    doc = {'runs': runs}
    mesta = [run for run in runs if run in city_runs]
    if mesta:
        doc['mesta'] = mesta
    with sftp.open('.index.json.uploading', 'wb') as target:
        target.write(json.dumps(doc).encode())
    # OpenSSH posix-rename nahradí index jednou operací. Bez podpory bezpečně selže.
    sftp.posix_rename('.index.json.uploading', 'index.json')


def publish(sftp, previous_runs, city_runs=()):
    """Nejprve dokončí nové adresáře, potom atomicky přepne veřejný seznam běhů."""
    runs = read_runs((DATA / 'index.json').read_bytes())
    if not runs:
        raise RuntimeError('Chybí zpracovaná předpověď; publikace zrušena.')
    if runs == previous_runs:
        print('Novější běh zatím není k dispozici.', flush=True)
        return False
    for run in runs:
        if run in previous_runs:
            continue
        make_dir(sftp, run)
        for source in sorted((DATA / run).glob('*.json')):
            sftp.put(str(source), f'{run}/{source.name}')
    switch_index(sftp, runs, city_runs)
    print(f'Publikován běh {runs[0]}.', flush=True)
    # Starší adresáře na hostingu nemažeme; veřejný index drží KEEP_RUNS běhů.
    return True


def publish_cities(sftp, runs, city_runs):
    """Nahraje města nejnovějšího běhu a teprve potom je přidá do veřejného seznamu."""
    run = runs[0]
    sources = sorted((DATA / run / 'mesta').glob('*.json'))
    if not {'index.json', 'summary.json'} <= {source.name for source in sources}:
        raise RuntimeError(f'Chybí zpracovaná města běhu {run}; publikace měst zrušena.')
    make_dir(sftp, f'{run}/mesta')
    for source in sources:
        sftp.put(str(source), f'{run}/mesta/{source.name}')
    switch_index(sftp, runs, [run, *city_runs])
    print(f'Publikována města běhu {run}.', flush=True)


def update_cities(client, remote, runs, city_runs):
    """Města po dokončení horské části: data nejnovějšího běhu (pokud na hostingu chybí) a stránky /mesta/."""
    import build_pages
    import fetch
    run = runs[0]
    folder = DATA / run / 'mesta'
    data = posixpath.join(remote, 'data')
    if run not in city_runs:
        # hory už jsou venku, ale města ne (první zapnutí nebo přerušený přenos): běh se zpracuje znovu
        if not (folder / 'index.json').exists():
            fetch.main()
        with client.open_sftp() as sftp:
            sftp.chdir(data)
            publish_cities(sftp, runs, city_runs)
    elif not (folder / 'index.json').exists():
        folder.mkdir(parents=True, exist_ok=True)
        with client.open_sftp() as sftp:
            sftp.chdir(data)
            for name in ('index.json', 'summary.json'):
                sftp.get(f'{run}/mesta/{name}', str(folder / name))
    count = build_pages.write_city_pages(SITE, DATA, run)
    print(f'Vygenerováno {count} stránek měst.', flush=True)
    files = {f.relative_to(SITE).as_posix(): f for f in (SITE / 'mesta').rglob('*') if f.is_file()}
    with client.open_sftp() as sftp:
        sftp.chdir(remote)
        upload(sftp, with_assets(files))


def upload(sftp, files):
    """Nahraje změněné soubory {cesta na hostingu: místní soubor}; každý se přepne až po úplném přenosu."""
    try:
        with sftp.open(MANIFEST, 'rb') as f:
            known = json.loads(f.read())
    except (OSError, ValueError):
        known = {}
    hashes = {remote: hashlib.sha256(Path(source).read_bytes()).hexdigest() for remote, source in files.items()}
    changed = {remote: source for remote, source in files.items() if known.get(remote) != hashes[remote]}
    dirs = set()
    # stránky až nakonec: sdílený styl a skript, na které odkazují, už na hostingu musí být
    for remote, source in sorted(changed.items(), key=lambda item: (item[0].endswith('.html'), item[0])):
        parent = posixpath.dirname(remote)
        parts = parent.split('/') if parent else []
        for i in range(len(parts)):
            d = '/'.join(parts[:i + 1])
            if d in dirs:
                continue
            try:
                sftp.mkdir(d)
            except OSError:
                if not stat.S_ISDIR(sftp.stat(d).st_mode):
                    raise
            dirs.add(d)
        sftp.put(str(source), remote + '.uploading')
        sftp.posix_rename(remote + '.uploading', remote)
    with sftp.open(MANIFEST + '.uploading', 'wb') as f:
        f.write(json.dumps({**known, **hashes}, sort_keys=True).encode())
    sftp.posix_rename(MANIFEST + '.uploading', MANIFEST)
    print(f'Nahráno {len(changed)} změněných souborů z {len(files)}.', flush=True)
    for remote in sorted(changed):
        print(f'  {remote}', flush=True)


def with_assets(files):
    """Přidá sdílený styl a skript (build_pages.shared_assets), na které odkazují nahrávané stránky,
    aby stránka obnovená mimo celé nasazení nikdy neodkazovala na soubor, který na hostingu ještě není.
    Nezměněné soubory upload() přeskočí."""
    out = dict(files)
    for remote, source in files.items():
        if remote.endswith('.html'):
            for name in re.findall(r'/assets/(app\.[0-9a-f]+\.(?:css|js))', Path(source).read_text()):
                out[f'assets/{name}'] = SITE / 'assets' / name
    return out


def site_files(static):
    files = {}
    if static:
        for f in WEB.rglob('*'):
            rel = f.relative_to(WEB).as_posix()
            if f.is_file() and rel != 'index.html' and f.name != '.DS_Store' and not rel.startswith(SKIP):
                files[rel] = f
    for f in SITE.rglob('*'):
        if f.is_file():
            files[f.relative_to(SITE).as_posix()] = f
    return files


def connect(client, config, waits=CONNECT_WAITS):
    """Připojení k hostingu s opakováním: server občas pár minut neodpovídá a celá aktualizace kvůli tomu padala.
    Odmítnuté heslo ani cizí klíč serveru se neopakují."""
    import paramiko
    for wait in (*waits, None):
        try:
            return client.connect(
                config['SFTP_HOST'], port=int(config['SFTP_PORT']),
                username=config['SFTP_USER'], password=config['SFTP_PASSWORD'],
                look_for_keys=False, allow_agent=False, timeout=30,
                auth_timeout=30, banner_timeout=30,
            )
        except (paramiko.AuthenticationException, paramiko.BadHostKeyException):
            raise
        except (OSError, EOFError, paramiko.SSHException) as error:
            if wait is None:
                raise
            print(f'Hosting neodpovídá ({type(error).__name__}), další pokus za {wait} s.', flush=True)
            time.sleep(wait)


def main():
    import paramiko
    import build_pages
    import fetch
    import snow
    import avalanche
    import alerts
    import rescue

    keys = ('SFTP_HOST', 'SFTP_PORT', 'SFTP_USER', 'SFTP_PASSWORD', 'SFTP_REMOTE_DIR')
    config = {key: os.environ.get(key, '') for key in keys}
    for key, value in config.items():
        if not value:
            raise ValueError(f'Chybí GitHub Secret {key}.')
    remote = config['SFTP_REMOTE_DIR'].rstrip('/')
    if remote != '/public_html':
        raise ValueError('Očekávaný cílový adresář je /public_html.')
    with paramiko.SSHClient() as client:
        client.load_host_keys(str(ROOT / 'meteogram' / 'hosting_known_hosts'))
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        connect(client, config)
        client.get_transport().set_keepalive(30)
        with client.open_sftp() as sftp:
            sftp.chdir(posixpath.join(remote, 'data'))
            raw, previous = remote_runs(sftp)
        city_runs = read_runs(raw, 'mesta')
        # Celostátní výstrahy se obnovují i bez nového běhu ALADINu.
        try:
            alerts.main()
        except Exception as error:
            print(f'Obnovení výstrah selhalo: {error}', flush=True)
            alerts.save(alerts.unavailable())
        with client.open_sftp() as sftp:
            sftp.chdir(remote)
            upload(sftp, {'data/alerts.json': alerts.OUT})
        # Zprávy Horské služby: při výpadku zdroje necháme na webu poslední zveřejněné.
        try:
            rescue.main()
            with client.open_sftp() as sftp:
                sftp.chdir(remote)
                upload(sftp, {'data/rescue.json': rescue.OUT})
        except Exception as error:
            print(f'Obnovení zpráv Horské služby selhalo: {error}', flush=True)
        # Sněhová měření se obnovují nezávisle na tom, zda vyšel nový ALADIN.
        snow_ready = False
        try:
            snow.main()
            snow_ready = True
        except Exception as error:
            print(f'Obnovení sněhu selhalo: {error}', flush=True)
            # Nový runner nesmí při výpadku zdroje přepsat poslední zveřejněná data.
            try:
                with client.open_sftp() as sftp:
                    with sftp.open(posixpath.join(remote, 'data/snow.json'), 'rb') as source:
                        saved = source.read()
                snapshot = json.loads(saved)
                if snapshot.get('version') != 1 or not snapshot.get('stations') or not snapshot.get('latest_at'):
                    raise ValueError('Neplatný uložený sněhový přehled.')
                DATA.mkdir(parents=True, exist_ok=True)
                snow.OUT.write_bytes(saved)
                snow_ready = True
            except (OSError, ValueError):
                print('Předchozí sněhová data zatím nejsou k dispozici.', flush=True)
        if snow_ready:
            build_pages.write_snow_page(SITE, DATA)
            with client.open_sftp() as sftp:
                sftp.chdir(remote)
                upload(sftp, with_assets({
                    'snehove-zpravodajstvi/index.html': SITE / 'snehove-zpravodajstvi/index.html',
                    'data/snow-fragment.html': SITE / 'data/snow-fragment.html',
                    'data/snow.json': snow.OUT,
                }))
        # Bez dostupného zdroje nevystavujeme dřívější stupeň jako dnešní bulletin.
        try:
            avalanche.main()
        except Exception as error:
            print(f'Obnovení lavinového bulletinu selhalo: {error}', flush=True)
            avalanche.save(avalanche.unavailable())
        build_pages.write_avalanche_page(SITE, DATA)
        with client.open_sftp() as sftp:
            sftp.chdir(remote)
            upload(sftp, with_assets({
                'lavinova-predpoved/index.html': SITE / 'lavinova-predpoved/index.html',
                'data/avalanche-fragment.html': SITE / 'data/avalanche-fragment.html',
                'data/avalanche.json': avalanche.OUT,
            }))
        runs = fetch.list_runs()
        needed = set(fetch.FIELDS) | {fetch.OROGRAPHY}
        complete = sorted((run for run, fields in runs.items() if needed <= fields.keys()), reverse=True)
        if not complete:
            raise RuntimeError('ČHMÚ neposkytlo žádný úplný běh.')
        published = False
        deploy = os.environ.get('GITHUB_EVENT_NAME') not in ('schedule', 'repository_dispatch')
        cities_due = False
        if previous and complete[0] <= max(previous):
            print('Na hostingu už je nejnovější dostupný běh.', flush=True)
            cities_due = bool(fetch.CITIES) and complete[0] == previous[0] and previous[0] not in city_runs
            if deploy or cities_due:
                with client.open_sftp() as sftp:
                    sftp.chdir(posixpath.join(remote, 'data'))
                    restore_latest(sftp, raw, previous)
        else:
            with client.open_sftp() as sftp:
                sftp.chdir(posixpath.join(remote, 'data'))
                previous = restore(sftp)
            if not fetch.main():
                raise RuntimeError('Nový běh se nepodařilo zpracovat; hosting zůstává beze změny.')
            with client.open_sftp() as sftp:
                sftp.chdir(posixpath.join(remote, 'data'))
                published = publish(sftp, previous, city_runs)
                previous = read_runs((DATA / 'index.json').read_bytes())
        if published or deploy:
            build_pages.main(SITE, DATA, list_cities=bool(fetch.CITIES))
            with client.open_sftp() as sftp:
                sftp.chdir(remote)
                upload(sftp, site_files(static=deploy))
        if fetch.CITIES and (published or deploy or cities_due):
            update_cities(client, remote, previous, city_runs)


if __name__ == '__main__':
    main()
