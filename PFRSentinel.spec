# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller spec file for PFR Sentinel
LEAN BUILD - Only includes packages actually used by production code

Required packages (from requirements.txt):
- PySide6, qfluentwidgets (UI)
- Pillow, numpy, opencv-python (Image processing)
- requests (HTTP/Discord)
- watchdog (File monitoring)
- zwoasi (ZWO camera - optional)
- onnxruntime (ML inference - lightweight)

EXCLUDED (ML/dev packages - NOT bundled):
- torch, torchvision (use ONNX models instead)
- scikit-learn, matplotlib, astropy
(scipy IS bundled — required for all-sky fisheye calibration)
"""

import sys
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, collect_all

block_cipher = None

# ============================================================================
# VERSION INFO - Read from version.py (single source of truth)
# ============================================================================

# Parse version from version.py
version_file = os.path.join(os.path.dirname(os.path.abspath(SPEC)), 'version.py')
version_str = "0.0.0"
try:
    with open(version_file, 'r') as f:
        for line in f:
            if line.startswith('__version__'):
                version_str = line.split('=')[1].strip().strip('"\'')
                break
    print(f"[OK] Version from version.py: {version_str}")
except Exception as e:
    print(f"[WARN] Could not read version.py: {e}")

# "3.2.3" -> (3, 2, 3, 0). A CI dev build is stamped "3.7.7-dev.14" by
# scripts/ci/set_dev_version.py; Windows version fields are integers only, so
# the dev counter takes the fourth slot -> (3, 7, 7, 14). The full string
# survives as ProductVersion.
import re
_version_match = re.match(r'(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?$', version_str)
if _version_match is None:
    raise SystemExit(f"[FAIL] Unrecognised version in version.py: {version_str!r}")
version_tuple = tuple(int(g or 0) for g in _version_match.groups())
file_version_str = '.'.join(str(p) for p in version_tuple)

# Create Windows version info structure dynamically.
# PyInstaller.utils.win32 imports pywin32 machinery that only exists on Windows,
# so this has to stay inside the platform guard — at module scope it made the
# spec unparseable on macOS and Linux (issue #38). EXE(version=None) is the
# documented no-op everywhere else.
IS_WINDOWS = sys.platform == 'win32'
version_info = None

if IS_WINDOWS:
    from PyInstaller.utils.win32.versioninfo import (
        VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable,
        StringStruct, VarFileInfo, VarStruct
    )

    version_info = VSVersionInfo(
        ffi=FixedFileInfo(
            filevers=version_tuple,
            prodvers=version_tuple,
            mask=0x3f,
            flags=0x0,
            OS=0x40004,
            fileType=0x1,
            subtype=0x0,
            date=(0, 0)
        ),
        kids=[
            StringFileInfo([
                StringTable(
                    '040904B0',
                    [
                        StringStruct('CompanyName', 'Paul Fox-Reeks'),
                        StringStruct('FileDescription', 'PFR Sentinel - Astrophotography Image Processor'),
                        StringStruct('FileVersion', file_version_str),
                        StringStruct('InternalName', 'PFRSentinel'),
                        StringStruct('LegalCopyright', 'Copyright (c) 2024-2026 Paul Fox-Reeks'),
                        StringStruct('OriginalFilename', 'PFRSentinel.exe'),
                        StringStruct('ProductName', 'PFR Sentinel'),
                        StringStruct('ProductVersion', version_str),
                    ]
                )
            ]),
            VarFileInfo([VarStruct('Translation', [1033, 1200])])
        ]
    )

print(f"[OK] Version info generated: {version_tuple}" if IS_WINDOWS
      else "[INFO] Non-Windows build: no VSVersionInfo resource")

# ============================================================================
# COLLECT REQUIRED PACKAGES
# ============================================================================

# --- qfluentwidgets (Fluent Design UI components) ---
try:
    fluent_datas, fluent_binaries, fluent_hiddenimports = collect_all('qfluentwidgets')
    print(f"[OK] qfluentwidgets: {len(fluent_datas)} datas, {len(fluent_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] qfluentwidgets: {e}")
    fluent_datas, fluent_binaries, fluent_hiddenimports = [], [], []

# --- requests (Discord webhooks, weather API) ---
try:
    requests_datas, requests_binaries, requests_hiddenimports = collect_all('requests')
    print(f"[OK] requests: {len(requests_datas)} datas, {len(requests_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] requests: {e}")
    requests_datas, requests_binaries, requests_hiddenimports = [], [], []

# --- jaraco (required by pkg_resources/setuptools) ---
try:
    jaraco_datas, jaraco_binaries, jaraco_hiddenimports = collect_all('jaraco')
    print(f"[OK] jaraco: {len(jaraco_datas)} datas, {len(jaraco_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] jaraco: {e}")
    jaraco_datas, jaraco_binaries, jaraco_hiddenimports = [], [], []

# --- platformdirs (runtime dependency: services/utils_paths.py app-data root) ---
try:
    platformdirs_datas, platformdirs_binaries, platformdirs_hiddenimports = collect_all('platformdirs')
    print(f"[OK] platformdirs: {len(platformdirs_datas)} datas, {len(platformdirs_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] platformdirs: {e}")
    platformdirs_datas, platformdirs_binaries, platformdirs_hiddenimports = [], [], []

# --- posthog (analytics) ---
try:
    posthog_datas, posthog_binaries, posthog_hiddenimports = collect_all('posthog')
    print(f"[OK] posthog: {len(posthog_datas)} datas, {len(posthog_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] posthog: {e}")
    posthog_datas, posthog_binaries, posthog_hiddenimports = [], [], []

# --- backoff (posthog dependency) ---
try:
    backoff_datas, backoff_binaries, backoff_hiddenimports = collect_all('backoff')
    print(f"[OK] backoff: {len(backoff_datas)} datas, {len(backoff_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] backoff: {e}")
    backoff_datas, backoff_binaries, backoff_hiddenimports = [], [], []

# --- opentelemetry (PostHog log forwarding) ---
# OTel resolves exporters/processors via entry points and lazy imports, so
# collect_all is required to bundle the full pipeline. Spread across packages.
otel_datas, otel_binaries, otel_hiddenimports = [], [], []
for _otel_pkg in (
    'opentelemetry.sdk',
    'opentelemetry.exporter.otlp.proto.http',
    'opentelemetry.exporter.otlp.proto.common',
):
    try:
        _d, _b, _h = collect_all(_otel_pkg)
        otel_datas += _d
        otel_binaries += _b
        otel_hiddenimports += _h
        print(f"[OK] {_otel_pkg}: {len(_d)} datas, {len(_h)} imports")
    except Exception as e:
        print(f"[WARN] {_otel_pkg}: {e}")

# --- Google API client (YouTube timelapse uploads) ---
google_packages = [
    'googleapiclient',
    'google_auth_oauthlib',
    'google.auth',
    'httplib2',
    'oauthlib',
    'requests_oauthlib',
    'uritemplate',
]
google_hidden_modules = [
]
google_datas, google_binaries, google_hiddenimports = [], [], []
for pkg in google_packages:
    try:
        datas, binaries, imports = collect_all(pkg)
        google_datas += datas
        google_binaries += binaries
        google_hiddenimports += imports
        print(f"[OK] {pkg}: {len(datas)} datas, {len(imports)} imports")
    except Exception as e:
        print(f"[WARN] {pkg}: {e}")

google_hiddenimports += google_hidden_modules

# --- scipy (all-sky lens calibration: optimize + spatial.distance + stats) ---
try:
    scipy_datas, scipy_binaries, scipy_hiddenimports = collect_all('scipy')
    print(f"[OK] scipy: {len(scipy_datas)} datas, {len(scipy_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] scipy: {e}")
    scipy_datas, scipy_binaries, scipy_hiddenimports = [], [], []

# --- onnxruntime (ML inference - lightweight, minimal collection) ---
try:
    # Only collect onnxruntime core, not all the tools/transformers
    from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs
    onnx_datas = collect_data_files('onnxruntime')
    onnx_binaries = collect_dynamic_libs('onnxruntime')
    onnx_hiddenimports = ['onnxruntime', 'onnxruntime.capi', 'onnxruntime.capi._pybind_state']
    print(f"[OK] onnxruntime: {len(onnx_datas)} datas, {len(onnx_hiddenimports)} imports")
except Exception as e:
    print(f"[WARN] onnxruntime: {e}")
    onnx_datas, onnx_binaries, onnx_hiddenimports = [], [], []

# --- Python 3.13 critical: xml.parsers.expat binary ---
xml_binaries = []
try:
    dll_path = os.path.join(sys.base_prefix, 'DLLs')
    for pyd in ['pyexpat.pyd', '_elementtree.pyd']:
        pyd_path = os.path.join(dll_path, pyd)
        if os.path.exists(pyd_path):
            xml_binaries.append((pyd_path, '.'))
            print(f"[OK] {pyd}: found")
except Exception as e:
    print(f"[WARN] XML binaries: {e}")

# ============================================================================
# DATA FILES
# ============================================================================

added_files = [
    ('version.py', '.'),
    ('assets/app_icon.ico', 'assets'),
    ('assets/app_icon.png', 'assets'),
    ('assets/app_icon.icns', 'assets'),
    # Bundled overlay font so text overlays render the same on every OS
    # (services/font_loader.py). OFL-licensed; the licence ships beside it.
    ('assets/fonts/SpaceGrotesk-Medium.ttf', 'assets/fonts'),
    ('assets/fonts/OFL-SpaceGrotesk.txt', 'assets/fonts'),
    # Heading font for the Halloween special theme (ui/theme/special_themes.py)
    ('assets/fonts/Creepster-Regular.ttf', 'assets/fonts'),
    ('assets/fonts/OFL-Creepster.txt', 'assets/fonts'),
    # Heading font for the Christmas special theme. Apache 2.0; the licence ships beside it.
    ('assets/fonts/MountainsofChristmas-Bold.ttf', 'assets/fonts'),
    ('assets/fonts/Apache-MountainsofChristmas.txt', 'assets/fonts'),
    # ML models (ONNX format for production)
    # v2 = DINOv2 roof model (Apache 2.0, licence beside it); v1 is the fallback
    ('ml/models/roof_classifier_v2.onnx', 'ml/models'),
    ('ml/models/LICENSE-dinov2.txt', 'ml/models'),
    ('ml/models/roof_classifier_v1.onnx', 'ml/models'),
    # sky v2 = a small head on the roof v2 model's DINOv2 features; v1 is the fallback
    ('ml/models/sky_classifier_v2.onnx', 'ml/models'),
    ('ml/models/sky_classifier_v1.onnx', 'ml/models'),
    # All-sky overlay catalog data
    ('star_data/bsc5-short.json', 'star_data'),
    ('star_data/messier_list.json', 'star_data'),
    ('star_data/NGC.csv', 'star_data'),
    ('star_data/constellations.json', 'star_data'),
]

if IS_WINDOWS:
    added_files += [
        ('ASICamera2.dll', '.'),
        # NINA Advanced Sequencer helpers. Shipped as loose scripts (not frozen)
        # because the user points a NINA "External Script" instruction at the
        # .bat by path — it has to exist on disk next to the install. NINA is
        # Windows-only, so they are too.
        ('scripts/nina/Invoke-SentinelCapture.ps1', 'scripts/nina'),
        ('scripts/nina/sentinel-capture-start.bat', 'scripts/nina'),
        ('scripts/nina/sentinel-capture-stop.bat', 'scripts/nina'),
        ('scripts/nina/README.md', 'scripts/nina'),
    ]

# ZWO SDK for macOS, staged by scripts/ci/stage_zwo_sdk_macos.py from the
# committed universal libASICamera2.dylib: the arm64 slice, Homebrew libusb
# beside it, its libusb reference made @rpath-relative, re-signed. The
# committed file itself is never bundled: its arm64 slice links libusb at an
# absolute Homebrew path the user's Mac may not have. Binaries rather than
# datas, so PyInstaller's macOS pass rewrites and re-signs them with everything
# else. Conditional like the NINA DLL: without it the app still runs, and the
# Capture tab can be pointed at a library installed elsewhere.
#
# Linux keeps the rule from #39: ZWO's .so is a per-CPU download, bundled only
# when the builder dropped it at the repo root.
zwo_binaries = []
if sys.platform.startswith('linux'):
    if os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(SPEC)), 'libASICamera2.so')):
        added_files.append(('libASICamera2.so', '.'))
        print("[OK] ZWO SDK: bundled libASICamera2.so")
    else:
        print("[WARN] libASICamera2.so not found at the repo root "
              "- building WITHOUT a bundled ZWO SDK")
elif sys.platform == 'darwin':
    _zwo_dir = os.path.join(os.path.dirname(os.path.abspath(SPEC)), 'build', 'zwo-macos')
    _zwo_libs = ['libASICamera2.dylib', 'libusb-1.0.0.dylib']
    if all(os.path.isfile(os.path.join(_zwo_dir, lib)) for lib in _zwo_libs):
        zwo_binaries = [(os.path.join(_zwo_dir, lib), '.') for lib in _zwo_libs]
        for notice in ('ZWO-LICENSE.txt', 'libusb-COPYING.txt'):
            if os.path.isfile(os.path.join(_zwo_dir, notice)):
                added_files.append((os.path.join(_zwo_dir, notice), 'licenses'))
        print("[OK] ZWO SDK (macOS): bundled")
    else:
        print("[WARN] ZWO SDK not staged in build/zwo-macos - building WITHOUT camera "
              "support; run scripts/ci/stage_zwo_sdk_macos.py first")

# NINA plugin DLL — built by build_sentinel.bat from nina-plugin/ and staged
# here. Conditional: PyInstaller aborts the whole build on a datas entry whose
# source is missing, and a source checkout without the .NET SDK legitimately has
# no DLL. services/nina_plugin_install.py handles the absent bundle at runtime
# (STATUS/RESULT "bundle missing"), so skipping it degrades gracefully.
_nina_plugin_dll = os.path.join(
    os.path.dirname(os.path.abspath(SPEC)), 'nina_plugin', 'PFRSentinel.NINA.dll'
)
if os.path.isfile(_nina_plugin_dll):
    added_files.append(('nina_plugin/PFRSentinel.NINA.dll', 'nina_plugin'))
    print("[OK] NINA plugin DLL: bundled")
else:
    print("[WARN] NINA plugin DLL not found at nina_plugin/PFRSentinel.NINA.dll "
          "- building WITHOUT the NINA plugin")

# ============================================================================
# HIDDEN IMPORTS - Only what we actually use
# ============================================================================

hiddenimports = [
    # --- Core image processing ---
    'PIL', 'PIL.Image', 'PIL.ImageDraw', 'PIL.ImageFont', 'PIL.ImageEnhance',
    'numpy',
    'cv2',
    
    # --- PySide6 (only modules we use) ---
    'PySide6.QtCore', 'PySide6.QtGui', 'PySide6.QtWidgets',
    'PySide6.QtSvg', 'PySide6.QtXml',
    
    # --- Fluent Widgets ---
    'qfluentwidgets',
    
    # --- HTTP/Network ---
    'requests', 'urllib3', 'certifi', 'charset_normalizer', 'idna',
    'http.server', 'socketserver',

    # --- Analytics (PostHog) ---
    'posthog', 'posthog.client', 'posthog.consumer', 'posthog.request',
    'posthog.version', 'posthog.exception_capture', 'posthog.exception_utils',
    'posthog.feature_flags', 'posthog.poller', 'posthog.utils', 'posthog.types',
    'posthog.contexts', 'posthog.args', 'posthog.flag_definition_cache',
    'backoff', 'six', 'python_dateutil', 'dateutil', 'distro',

    # --- YouTube uploads / Google API client ---
    'googleapiclient', 'googleapiclient.discovery', 'googleapiclient.http',
    'googleapiclient.discovery_cache', 'googleapiclient.discovery_cache.documents',
    'google_auth_oauthlib', 'google_auth_oauthlib.flow',
    'google.auth', 'google.auth.transport.requests', 'google.auth.exceptions',
    'google.oauth2', 'google.oauth2.credentials',
    'httplib2', 'oauthlib', 'requests_oauthlib',
    'uritemplate',
    
    # --- XML (Python 3.13 fix) ---
    'xml', 'xml.parsers', 'xml.parsers.expat',
    'xml.etree', 'xml.etree.ElementTree',
    
    # --- File monitoring ---
    'watchdog', 'watchdog.observers', 'watchdog.events',
    
    # --- ZWO Camera (optional, fails gracefully) ---
    'zwoasi',

    # --- ASCOM Alpaca camera (imported lazily by session_factory) ---
    'services.camera.alpaca', 'services.camera.alpaca.alpaca_camera',
    'services.camera.alpaca.alpaca_capture_frame', 'services.camera.alpaca.alpaca_connection',
    'services.camera.alpaca.alpaca_device', 'services.camera.alpaca.alpaca_probe',
    'services.camera.alpaca.alpaca_download', 'services.camera.alpaca.alpaca_shared_camera',
    'services.camera.alpaca.alpaca_frame_budget', 'services.camera.alpaca.alpaca_static_info',
    'services.camera.alpaca.alpaca_warnings',
    # Discovery's per-interface broadcasts (pure Python; picks a backend per OS).
    'ifaddr', 'ifaddr._shared', 'ifaddr._win32', 'ifaddr._posix',
    
    # --- Package management (Python 3.13 compatibility) ---
    'importlib.metadata', 'importlib.resources',
    'pkg_resources',
    'jaraco', 'jaraco.text', 'jaraco.context', 'jaraco.functools',
    'more_itertools', 'autocommand',
    'platformdirs',
    
    # --- Scipy (calibration) — full collection via collect_all above ---

    # --- All-sky overlay modules ---
    'services.allsky', 'services.allsky.coords', 'services.allsky.catalogs',
    'services.allsky.planets', 'services.allsky.fisheye',
    'services.allsky.calibration', 'services.allsky.star_centroid',
    'services.allsky.label_collision', 'services.allsky.overlay_renderer',
    'services.allsky.render_grid', 'services.allsky.render_constellations',
    'services.allsky.render_objects',
    'services.allsky.calibration_service', 'services.allsky.calibration_quality',
    'services.allsky.pole_finder', 'services.allsky.pole_consensus',
    'services.allsky.model_admission', 'services.allsky.model_replacement',

    # --- App modules ---
    'services', 'services.config', 'services.config_defaults', 'services.logger', 'services.processor',
    'services.watcher', 'services.zwo_camera', 'services.camera_connection',
    'services.camera_calibration', 'services.camera_utils', 'services.cleanup',
    'services.color_balance', 'services.web_output',
    'services.discord_alerts', 'services.headless_runner', 'services.weather',
    'services.ml_service', 'services.ascom_safety', 'services.posthog_service',
    'services.posthog_logs',
    'services.youtube_auth', 'services.youtube_config', 'services.youtube_upload',
    'services.youtube_upload_state', 'services.timelapse_publishers',
    'ui', 'ui.main_window', 'ui.theme', 'ui.components', 'ui.panels',
    'ui.controllers', 'ui.system_tray_qt',
    
    # --- ML modules ---
    'ml', 'ml.roof_classifier', 'ml.roof_classifier_dino', 'ml.sky_classifier', 'ml.sky_classifier_dino',
    'onnxruntime',
] + fluent_hiddenimports + requests_hiddenimports + jaraco_hiddenimports + platformdirs_hiddenimports + onnx_hiddenimports + posthog_hiddenimports + backoff_hiddenimports + otel_hiddenimports + scipy_hiddenimports + google_hiddenimports

# ============================================================================
# ANALYSIS
# ============================================================================

# macOS: keep OpenCV's Python package in the PYZ archive. The cv2 hook collects
# it as source ('py'), and in an .app PyInstaller moves source files to
# Contents/Resources, leaving symlinks in Contents/Frameworks beside the
# compiled extension. cv2's loader finds itself with os.path.realpath(__file__),
# follows the symlink into Resources, can't see the extension there, re-imports
# the package and dies with "recursion is detected during loading of cv2
# binary extensions". From the archive, __file__ sits in Frameworks/cv2 next to
# the extension. Overrides the hook; Windows keeps the hook's default.
module_collection_mode = {'cv2': 'pyz'} if sys.platform == 'darwin' else {}

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=zwo_binaries + fluent_binaries + requests_binaries + jaraco_binaries + platformdirs_binaries + onnx_binaries + xml_binaries + posthog_binaries + backoff_binaries + otel_binaries + scipy_binaries + google_binaries,
    datas=added_files + fluent_datas + requests_datas + jaraco_datas + platformdirs_datas + onnx_datas + posthog_datas + backoff_datas + otel_datas + scipy_datas + google_datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # === CRITICAL: Exclude ML/heavy packages (use ONNX instead) ===
        'torch', 'torchvision', 'torchaudio',
        'onnx',  # onnx package (model format), NOT onnxruntime (inference)
        'tensorflow', 'keras',
        'sklearn', 'scikit-learn',
        'pandas',
        'matplotlib', 'mpl_toolkits',
        'seaborn', 'plotly',
        'astropy',  # FITS writes go through services/fits_writer.py, which needs no astropy
        # Note: scipy is intentionally NOT excluded (needed for calibration)
        'sympy',  # Not needed
        
        # === Exclude unused stdlib ===
        'tkinter', 'tk', 'tcl', '_tkinter',
        'ttkbootstrap',  # Old UI framework
        'IPython', 'jupyter', 'notebook',
        'pytest', 'doctest',
        # 'unittest' is NOT excluded — scipy imports it internally at runtime
        'setuptools', 'wheel', 'pip',
        # NOTE: do NOT exclude 'distutils'. On Python 3.12+ there is no stdlib
        # distutils; PyInstaller's hook-distutils aliases setuptools._distutils
        # -> distutils. Excluding distutils makes that alias target an
        # ExcludedModule and the build dies with "Target module distutils
        # already imported as ExcludedModule" (triggered by the google/oauth
        # libs pulling in setuptools). Nothing here imports distutils at runtime.
        'lib2to3',
        # 'pydoc', 'xmlrpc' — used transitively by scipy stdlib imports
        
        # === Exclude unused PySide6 modules ===
        # QtNetwork is NOT excluded — services/single_instance.py uses
        # QLocalServer/QLocalSocket for the single-instance guard.
        'PySide6.QtWebEngine', 'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
        'PySide6.Qt3DCore', 'PySide6.Qt3DRender', 'PySide6.Qt3DInput',
        'PySide6.Qt3DLogic', 'PySide6.Qt3DAnimation', 'PySide6.Qt3DExtras',
        'PySide6.QtCharts', 'PySide6.QtDataVisualization',
        'PySide6.QtMultimedia', 'PySide6.QtMultimediaWidgets',
        'PySide6.QtQuick', 'PySide6.QtQuickWidgets', 'PySide6.QtQuickControls2',
        'PySide6.QtQml', 'PySide6.QtSql', 'PySide6.QtTest',
        'PySide6.QtBluetooth', 'PySide6.QtNfc', 'PySide6.QtSerialPort',
        'PySide6.QtSerialBus', 'PySide6.QtSensors', 'PySide6.QtTextToSpeech',
        'PySide6.QtHelp', 'PySide6.QtDesigner', 'PySide6.QtUiTools',
        'PySide6.QtPrintSupport', 'PySide6.QtConcurrent',
        'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets',
        'PySide6.QtRemoteObjects', 'PySide6.QtScxml', 'PySide6.QtStateMachine',
        'PySide6.QtWebSockets', 'PySide6.QtHttpServer', 'PySide6.QtPositioning',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
    module_collection_mode=module_collection_mode,
)

# ============================================================================
# BUILD
# ============================================================================

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Windows takes the .ico directly; macOS wants an .icns (generated from
# assets/Icon.png). Linux ignores EXE(icon=...) entirely — its desktop entry
# points at the PNG, which is Phase 5 (#41) packaging work.
if IS_WINDOWS:
    app_icon = 'assets/app_icon.ico'
elif sys.platform == 'darwin':
    app_icon = 'assets/app_icon.icns'
else:
    app_icon = None

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='PFRSentinel',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # DISABLED - triggers antivirus false positives
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=app_icon,
    # Version info generated dynamically from version.py (helps AV heuristics)
    version=version_info,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,  # DISABLED - triggers antivirus false positives
    upx_exclude=[],
    name='PFRSentinel',
)

# macOS: wrap the folder in an application bundle. Info.plist versions must be
# numeric, so a dev build's "3.7.10-dev.4" becomes 3.7.10 (short) and
# 3.7.10.4 (build), the same split the Windows FileVersion uses.
if sys.platform == 'darwin':
    app = BUNDLE(
        coll,
        name='PFR Sentinel.app',
        icon=app_icon,
        bundle_identifier='com.pfrsentinel.app',
        version='.'.join(str(p) for p in version_tuple[:3]),
        info_plist={
            'CFBundleDisplayName': 'PFR Sentinel',
            'CFBundleName': 'PFR Sentinel',
            'CFBundleVersion': file_version_str,
            'CFBundleShortVersionString': '.'.join(str(p) for p in version_tuple[:3]),
            'NSHighResolutionCapable': True,
            'NSHumanReadableCopyright': 'Copyright © Paul Fox-Reeks',
            # The web output and control API listen on the LAN; macOS 15 asks
            # the user before allowing that and shows this reason.
            'NSLocalNetworkUsageDescription':
                'PFR Sentinel serves the latest image and its status to other '
                'devices on your network when the web output is on.',
        },
    )
