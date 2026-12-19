from pathlib import Path
import plistlib
import shutil
import subprocess

src = Path(__file__).resolve().parent
root = src.parent.parent
market = root / 'work/market'
upstream = root / 'upstream'
app = src / 'staged/Klync.app'
contents = app / 'Contents'
resources = contents / 'Resources'
web = resources / 'web'
backend = resources / 'backend'
exe = contents / 'MacOS/Klync'
for folder in (web, backend, exe.parent, resources/'licenses'):
    folder.mkdir(parents=True, exist_ok=True)

shutil.copyfile(market/'vendor/klinecharts.min.js', web/'chart.js')
for name in ('style.css','paper.css','paper.js','watch-groups.js','features.js','overview.js','hub-layout.js','ai-panel.js','app.js','menubar.js'):
    shutil.copyfile(src/'ui'/name, web/name)
for icon_file in ('AppIcon.icns','AppIcon-dark-green.icns','AppIcon-dark-red.icns','AppIcon-light.icns','AppIcon-light-green.icns','AppIcon-light-red.icns'):
    shutil.copyfile(src/icon_file, resources/icon_file)
shutil.copyfile(market/'feeds.py', backend/'feeds.py')
shutil.copyfile(src/'paper.py', backend/'paper.py')
shutil.copyfile(src/'paper_markets.py', backend/'paper_markets.py')
shutil.copyfile(src/'market_request.py', backend/'market_request.py')
for name in ('market_calendar.py','calendar_schedule.csv'):
    shutil.copyfile(src/name, backend/name)
shutil.copyfile(src/'market_macro.py', backend/'market_macro.py')
shutil.copyfile(src/'market_overview.py', backend/'market_overview.py')
shutil.copyfile(src/'market_earnings.py', backend/'market_earnings.py')
shutil.copyfile(src/'ai_research.py', backend/'ai_research.py')
shutil.copyfile(src/'strategy_engine.py', backend/'strategy_engine.py')
berk_src = src / 'ai_berkshire'
berk_dst = resources / 'ai_berkshire'
if berk_src.is_dir():
    if berk_dst.exists():
        shutil.rmtree(berk_dst)
    shutil.copytree(berk_src, berk_dst)
for name in ('LICENSE','NOTICE'):
    shutil.copyfile(market/'vendor'/name, resources/'licenses'/name)
shutil.copyfile(upstream/'licenses/LICENSE-lightweight-charts', resources/'licenses/LICENSE-lightweight-charts')
shutil.copyfile(root/'LICENSE', resources/'licenses/Klync-LICENSE')

index = (src/'ui/index.html').read_text()
csp = """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self' file:; style-src 'self' file: 'unsafe-inline'; img-src 'self' file: data:; connect-src wss://data-stream.binance.vision wss://ws.okx.com:8443 wss://ws.kraken.com; base-uri 'none'; form-action 'none'">"""
(web/'index.html').write_text(index.replace('<meta charset="utf-8">','<meta charset="utf-8">'+csp))
mb_html = (src/'ui/menubar.html').read_text()
(web/'menubar.html').write_text(mb_html.replace('<meta charset="utf-8">','<meta charset="utf-8">'+csp))
info = dict(CFBundleExecutable='Klync', CFBundleIdentifier='local.kimura.klync.market',
            CFBundleName='Klync', CFBundleDisplayName='Klync', CFBundlePackageType='APPL',
            CFBundleInfoDictionaryVersion='6.0', CFBundleVersion='8', CFBundleShortVersionString='1.3.1',
            CFBundleIconFile='AppIcon', CFBundleDevelopmentRegion='zh_CN', NSHighResolutionCapable=True,
            LSMinimumSystemVersion='13.0', LSApplicationCategoryType='public.app-category.finance',
            NSPrincipalClass='NSApplication', NSHumanReadableCopyright='Klync · Chart engine powered by KLineChart © lihu, Apache-2.0')
(contents/'Info.plist').write_bytes(plistlib.dumps(info))
subprocess.run(['xcrun','clang','-Os','-fobjc-arc','-fmodules','-mmacosx-version-min=13.0',
                '-fmodules-cache-path='+str(src/'module-cache'),'-framework','AppKit','-framework','WebKit',
                str(src/'Main.m'),'-o',str(exe)],check=True)
