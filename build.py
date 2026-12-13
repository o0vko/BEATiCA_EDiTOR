import configparser
import json
import os
import platform
import plistlib
import re
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
CONFIG_PATH = ROOT / "pysidedeploy.spec"

# Pure Python packages the app imports at runtime.  pyside6-android-deploy only
# installs python3/shiboken6/PySide6, so these are appended to app.requirements
# and installed by python-for-android's pip step.
ANDROID_REQUIREMENTS = "pyjnius"

# MediaStore でギャラリーへ保存するため、Android 9 以前向けに書き込み権限を
# 付ける（Android 10 以降は MediaStore の自アプリ作成なら権限不要）。
ANDROID_PERMISSIONS = "WRITE_EXTERNAL_STORAGE"

# File extensions p4a must copy into the APK.  Its default list
# (py,png,jpg,kv,atlas) drops the app's sound effects.
ANDROID_INCLUDE_EXTS = "wav"

# buildozer defaults to portrait; the editor is designed for landscape.
ANDROID_ORIENTATION = "landscape"

# 全プラットフォーム共通の表示名とパッケージID（ウィンドウタイトルは別）
APP_DISPLAY_NAME = "BEAEDiT"
PACKAGE_ID = "net.m1m1q.beatica_editor"


def verify_android_apk(apk: Path) -> None:
    """Make sure QtLoader cannot reference a native library missing from the APK."""
    with zipfile.ZipFile(apk) as archive:
        native_libs = {
            Path(name).name
            for name in archive.namelist()
            if name.startswith("lib/") and name.endswith(".so")
        }
        abis = {
            name.split("/")[1]
            for name in archive.namelist()
            if name.startswith("lib/") and name.count("/") >= 2
        }
        resources = archive.read("resources.arsc")

    # load_local_libs entries use the full "lib<name>_<abi>.so" form.
    referenced = {
        match.decode("ascii")
        for match in re.findall(rb"lib[A-Za-z0-9_.+-]+\.so", resources)
    }
    missing = sorted(
        lib
        for lib in referenced
        if any(lib.endswith(f"_{abi}.so") for abi in abis) and lib not in native_libs
    )

    # qt_libs entries use "<abi>;Qt6<Module>_<abi>" (no lib prefix or .so).
    # QtLoader eagerly loads them before Python starts, so a missing Qt6
    # module must fail the build instead of crashing on the device.
    abi_suffixes = tuple(f"_{abi}" for abi in abis)
    qt_modules = {
        match.decode("ascii")
        for match in re.findall(rb"Qt6[A-Za-z0-9_.+-]+", resources)
    }
    missing_qt = sorted(
        f"lib{module}.so"
        for module in qt_modules
        if module.endswith(abi_suffixes) and f"lib{module}.so" not in native_libs
    )

    missing.extend(missing_qt)
    if missing:
        raise RuntimeError(
            f"{apk.name}: QtLoader references libraries that are not packaged: "
            + ", ".join(sorted(set(missing)))
        )


ICONS = {
    "Windows": "res/icon.ico",
    "Darwin": "res/icon.icns",
    "Linux": "res/icon.png",
}

# AppIcon.appiconset slots needed by Xcode.  pyside6-ios-deploy sets
# ASSETCATALOG_COMPILER_APPICON_NAME but never creates an asset catalog, so
# without this the IPA has no icon at all.  (filename, point size, scale, idiom)
IOS_APPICON_SLOTS = (
    ("AppIcon-20.png", 20, 1, "ipad"),
    ("AppIcon-20@2x.png", 20, 2, "iphone"),
    ("AppIcon-20@2x-ipad.png", 20, 2, "ipad"),
    ("AppIcon-20@3x.png", 20, 3, "iphone"),
    ("AppIcon-29.png", 29, 1, "ipad"),
    ("AppIcon-29@2x.png", 29, 2, "iphone"),
    ("AppIcon-29@2x-ipad.png", 29, 2, "ipad"),
    ("AppIcon-29@3x.png", 29, 3, "iphone"),
    ("AppIcon-40.png", 40, 1, "ipad"),
    ("AppIcon-40@2x.png", 40, 2, "iphone"),
    ("AppIcon-40@2x-ipad.png", 40, 2, "ipad"),
    ("AppIcon-40@3x.png", 40, 3, "iphone"),
    ("AppIcon-60@2x.png", 60, 2, "iphone"),
    ("AppIcon-60@3x.png", 60, 3, "iphone"),
    ("AppIcon-76.png", 76, 1, "ipad"),
    ("AppIcon-76@2x.png", 76, 2, "ipad"),
    ("AppIcon-83.5@2x.png", 83.5, 2, "ipad"),
    ("AppIcon-1024.png", 1024, 1, "ios-marketing"),
)

# Fixed 24-digit uppercase hex IDs for the injected Assets.xcassets entries.
IOS_ASSET_REF_ID = "BEA7C0DE0000000000000001"
IOS_ASSET_BUILD_ID = "BEA7C0DE0000000000000002"
# Injected Photos bridge (BEATICAPhotoSave.m).
IOS_PHOTO_REF_ID = "BEA7C0DE0000000000000003"
IOS_PHOTO_BUILD_ID = "BEA7C0DE0000000000000004"

IOS_PHOTO_SOURCE = r"""
#import <UIKit/UIKit.h>
#import <Photos/Photos.h>

// Python から ctypes.CDLL(None) で呼び出す。
// 成功/受付なら 1、画像変換失敗や権限拒否なら 0。
__attribute__((visibility("default")))
__attribute__((used))
int BEATICASavePNGToAlbum(const void *bytes, unsigned long length) {
    @autoreleasepool {
        if (bytes == NULL || length == 0) {
            return 0;
        }
        NSData *data = [NSData dataWithBytes:bytes length:length];
        UIImage *image = [UIImage imageWithData:data];
        if (image == nil) {
            return 0;
        }

        void (^saveBlock)(void) = ^{
            [[PHPhotoLibrary sharedPhotoLibrary] performChanges:^{
                [PHAssetChangeRequest creationRequestForAssetFromImage:image];
            } completionHandler:nil];
        };

        if (@available(iOS 14, *)) {
            PHAuthorizationStatus status =
                [PHPhotoLibrary authorizationStatusForAccessLevel:
                    PHAccessLevelAddOnly];
            if (status == PHAuthorizationStatusDenied ||
                status == PHAuthorizationStatusRestricted) {
                return 0;
            }
            [PHPhotoLibrary requestAuthorizationForAccessLevel:
                PHAccessLevelAddOnly
                handler:^(PHAuthorizationStatus newStatus) {
                    if (newStatus == PHAuthorizationStatusAuthorized ||
                        newStatus == PHAuthorizationStatusLimited) {
                        saveBlock();
                    }
                }];
        } else {
            PHAuthorizationStatus status =
                [PHPhotoLibrary authorizationStatus];
            if (status == PHAuthorizationStatusDenied ||
                status == PHAuthorizationStatusRestricted) {
                return 0;
            }
            [PHPhotoLibrary requestAuthorization:
                ^(PHAuthorizationStatus newStatus) {
                    if (newStatus == PHAuthorizationStatusAuthorized) {
                        saveBlock();
                    }
                }];
        }
        return 1;
    }
}
"""


def _add_ios_photo_bridge_to_project(project: Path) -> None:
    """Add BEATICAPhotoSave.m to the generated Xcode project."""
    pbxproj = project / "project.pbxproj"
    text = pbxproj.read_text(encoding="utf-8")
    if "BEATICAPhotoSave.m" in text:
        return

    build_section = "/* Begin PBXBuildFile section */\n"
    ref_section = "/* Begin PBXFileReference section */\n"
    if build_section not in text or ref_section not in text:
        raise RuntimeError("[IOS] Xcodeプロジェクトの形式が想定と異なります")

    text = text.replace(
        build_section,
        build_section
        + f"\t\t{IOS_PHOTO_BUILD_ID} /* BEATICAPhotoSave.m in Sources */ = "
        f"{{isa = PBXBuildFile; fileRef = {IOS_PHOTO_REF_ID} "
        "/* BEATICAPhotoSave.m */; };\n",
        1,
    )
    text = text.replace(
        ref_section,
        ref_section + f"\t\t{IOS_PHOTO_REF_ID} /* BEATICAPhotoSave.m */ = "
        "{isa = PBXFileReference; lastKnownFileType = sourcecode.c.objc; "
        'path = BEATICAPhotoSave.m; sourceTree = "<group>"; };\n',
        1,
    )

    main_group = re.search(r"mainGroup = ([0-9A-F]{24});", text)
    if not main_group:
        raise RuntimeError("[IOS] XcodeプロジェクトのmainGroupが見つかりません")
    group_id = main_group.group(1)
    group_re = re.compile(
        re.escape(f"\t\t{group_id} = {{\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n")
    )
    text, count = group_re.subn(
        lambda match: (
            match.group(0)
            + f"\t\t\t\t{IOS_PHOTO_REF_ID} /* BEATICAPhotoSave.m */,\n"
        ),
        text,
        count=1,
    )
    if count != 1:
        raise RuntimeError("[IOS] Xcodeプロジェクトのメイングループが見つかりません")

    sources_re = re.compile(
        r"(isa = PBXSourcesBuildPhase;\n"
        r"\t\t\tbuildActionMask = 2147483647;\n"
        r"\t\t\tfiles = \(\n)"
        r"(\t\t\t\);)"
    )
    text, count = sources_re.subn(
        rf"\g<1>\t\t\t\t{IOS_PHOTO_BUILD_ID} "
        "/* BEATICAPhotoSave.m in Sources */,\n\\g<2>",
        text,
        count=1,
    )
    if count != 1:
        raise RuntimeError(
            "[IOS] XcodeプロジェクトのSourcesビルド phase が見つかりません"
        )

    # Photos/UIKit を明示的にリンクする（モジュール自動リンクに依存しない）
    if "OTHER_LDFLAGS" not in text:
        text = text.replace(
            "buildSettings = {\n",
            "buildSettings = {\n"
            "\t\t\t\tOTHER_LDFLAGS = (\n"
            '\t\t\t\t\t"$(inherited)",\n'
            '\t\t\t\t\t"-framework", "Photos",\n'
            '\t\t\t\t\t"-framework", "UIKit",\n'
            '\t\t\t\t\t"-Wl,-u,_BEATICASavePNGToAlbum",\n'
            "\t\t\t\t);\n",
        )

    pbxproj.write_text(text, encoding="utf-8")


def _install_ios_photo_bridge(project: Path) -> None:
    """Install the Photos framework bridge used by the chart image export."""
    try:
        source = project.parent / "BEATICAPhotoSave.m"
        source.write_text(IOS_PHOTO_SOURCE, encoding="utf-8")
        _add_ios_photo_bridge_to_project(project)
    except Exception as e:  # noqa: BLE001
        # ブリッジが無くてもアプリ自体はビルドできるようにする。
        # その場合、画像保存はファイル書き出しへフォールバックする。
        print(f"[IOS] photo bridge injection failed: {e}")


def _write_ios_icon(source: Path, destination: Path, pixels: int) -> None:
    """Resize the source PNG with Qt, which is already a build dependency."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    image = QImage(str(source))
    if image.isNull():
        raise RuntimeError(f"[IOS] failed to read app icon: {source}")
    scaled = image.scaled(
        pixels,
        pixels,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    if not scaled.save(str(destination), "PNG"):
        raise RuntimeError(f"[IOS] failed to write app icon: {destination}")


def _create_ios_appicon_catalog(project_dir: Path, source_icon: Path) -> None:
    catalog = project_dir / "Assets.xcassets"
    appicon = catalog / "AppIcon.appiconset"
    appicon.mkdir(parents=True, exist_ok=True)
    (catalog / "Contents.json").write_text(
        '{\n  "info" : {\n    "author" : "xcode",\n    "version" : 1\n  }\n}\n',
        encoding="utf-8",
    )
    entries = []
    for filename, point_size, scale, idiom in IOS_APPICON_SLOTS:
        _write_ios_icon(source_icon, appicon / filename, int(point_size * scale))
        entries.append(
            {
                "filename": filename,
                "idiom": idiom,
                "scale": f"{scale}x",
                "size": f"{point_size:g}x{point_size:g}",
            }
        )
    contents = {"images": entries, "info": {"author": "xcode", "version": 1}}
    (appicon / "Contents.json").write_text(
        json.dumps(contents, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _add_ios_appicon_to_project(project: Path) -> None:
    """Reference Assets.xcassets from the generated Xcode project.

    The deploy tool's Resources build phase is empty, so the catalog is not
    compiled into Assets.car unless it is added to the pbxproj here.
    """
    pbxproj = project / "project.pbxproj"
    text = pbxproj.read_text(encoding="utf-8")
    if "Assets.xcassets" in text:
        return

    build_section = "/* Begin PBXBuildFile section */\n"
    ref_section = "/* Begin PBXFileReference section */\n"
    if build_section not in text or ref_section not in text:
        raise RuntimeError("[IOS] Xcodeプロジェクトの形式が想定と異なります")

    text = text.replace(
        build_section,
        build_section
        + f"\t\t{IOS_ASSET_BUILD_ID} /* Assets.xcassets in Resources */ = "
        f"{{isa = PBXBuildFile; fileRef = {IOS_ASSET_REF_ID} "
        "/* Assets.xcassets */; };\n",
        1,
    )
    text = text.replace(
        ref_section,
        ref_section + f"\t\t{IOS_ASSET_REF_ID} /* Assets.xcassets */ = "
        "{isa = PBXFileReference; lastKnownFileType = folder.assetcatalog; "
        'path = Assets.xcassets; sourceTree = "<group>"; };\n',
        1,
    )

    main_group = re.search(r"mainGroup = ([0-9A-F]{24});", text)
    if not main_group:
        raise RuntimeError("[IOS] XcodeプロジェクトのmainGroupが見つかりません")
    group_id = main_group.group(1)
    group_re = re.compile(
        re.escape(f"\t\t{group_id} = {{\n\t\t\tisa = PBXGroup;\n\t\t\tchildren = (\n")
    )
    text, count = group_re.subn(
        lambda match: (
            match.group(0) + f"\t\t\t\t{IOS_ASSET_REF_ID} /* Assets.xcassets */,\n"
        ),
        text,
        count=1,
    )
    if count != 1:
        raise RuntimeError("[IOS] Xcodeプロジェクトのメイングループが見つかりません")

    resources_re = re.compile(
        r"(isa = PBXResourcesBuildPhase;\n"
        r"\t\t\tbuildActionMask = 2147483647;\n"
        r"\t\t\tfiles = \(\n)"
        r"(\t\t\t\);)"
    )
    text, count = resources_re.subn(
        rf"\g<1>\t\t\t\t{IOS_ASSET_BUILD_ID} "
        "/* Assets.xcassets in Resources */,\n\\g<2>",
        text,
        count=1,
    )
    if count != 1:
        raise RuntimeError(
            "[IOS] XcodeプロジェクトのResourcesビルド phase が見つかりません"
        )

    pbxproj.write_text(text, encoding="utf-8")


def _install_ios_app_icon(project: Path, source_icon: Path) -> None:
    _create_ios_appicon_catalog(project.parent, source_icon)
    _add_ios_appicon_to_project(project)


def build_ios(config) -> None:
    """Xcode プロジェクトを生成し、サイドロ−ド用の未署名 IPA を作る。

    pyside6-ios-deploy は Xcode プロジェクトしか作らないので、xcodebuild で
    iphoneos 向けにビルドし、Payload/ で包んで IPA にしている。
    """
    import shutil
    import sys
    import urllib.request

    import PySide6

    version = PySide6.__version__
    base = "https://download.qt.io/official_releases/QtForPython"
    bundle_id = PACKAGE_ID
    app_name = APP_DISPLAY_NAME

    icon_path = ROOT / "res" / "icon.png"
    if not icon_path.is_file():
        raise FileNotFoundError(icon_path)
    config.set("app", "icon", str(icon_path.resolve()))
    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        config.write(f)

    def download(url: str, dest: Path) -> bool:
        print(f"[IOS] Downloading {url}")
        try:
            urllib.request.urlretrieve(url, dest)
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[IOS] Failed to download {url}: {e}")
            return False

    # iOS wheel は cp315 系のみ公開されている
    wheel_pyside = wheel_shiboken = None
    for tag in ("cp315-cp315", "cp314-cp314", "cp313-cp313"):
        pyside_name = f"pyside6-{version}-{version}-{tag}-ios_arm64.whl"
        shiboken_name = f"shiboken6-{version}-{version}-{tag}-ios_arm64.whl"
        pyside_ok = download(f"{base}/pyside6/{pyside_name}", ROOT / pyside_name)
        shiboken_ok = download(
            f"{base}/shiboken6/{shiboken_name}", ROOT / shiboken_name
        )
        if pyside_ok and shiboken_ok:
            wheel_pyside = str(ROOT / pyside_name)
            wheel_shiboken = str(ROOT / shiboken_name)
            break

    if not wheel_pyside or not wheel_shiboken:
        raise RuntimeError(
            f"[IOS] PySide6 {version} の iOS wheel が見つかりません（cp315 が必要）"
        )

    deploy = shutil.which("pyside6-ios-deploy")
    cmd = [deploy] if deploy else [sys.executable, "-m", "PySide6.scripts.ios_deploy"]

    # pyside6-ios-deploy は .py しかバンドルしない。assets/ を Qt リソース
    # (assets_rc.py) に変換して、アプリの .py として同梱する。
    subprocess.run(
        [sys.executable, str(ROOT / "build_scripts" / "generate_assets_rc.py")],
        check=True,
        cwd=ROOT,
    )

    cmd += [
        "-c",
        str(CONFIG_PATH),
        "--name",
        app_name,
        "--bundle-id",
        bundle_id,
        "--wheel-pyside",
        wheel_pyside,
        "--wheel-shiboken",
        wheel_shiboken,
    ]
    result = subprocess.run(cmd, check=False, cwd=ROOT)
    if result.returncode != 0:
        raise SystemExit(f"[IOS] pyside6-ios-deploy failed ({result.returncode})")

    projects = sorted(ROOT.glob(f"deployment/*/{app_name}.xcodeproj"))
    if not projects:
        raise RuntimeError("[IOS] Xcode プロジェクトが生成されませんでした")
    project = projects[0]
    print(f"[IOS] project: {project}")

    # pyside6-ios-deploy はアイコンを一切生成しないため、アセットカタログ
    # を作って Xcode プロジェクトの Resources に登録する。
    _install_ios_app_icon(project, icon_path)
    # 譜面画像を写真アルバムへ保存するための ObjC ブリッジ。
    _install_ios_photo_bridge(project)

    # 横向き固定と表示名・Bundle ID を Info.plist に反映
    # （pyside6-ios-deploy は Info.plist を xcodeproj と同じ階層に置く）
    plist = project.parent / "Info.plist"
    if not plist.is_file():
        plist = project.parent / app_name / "Info.plist"
    if plist.is_file():
        buddy = "/usr/libexec/PlistBuddy"
        for key, value in (
            ("CFBundleIdentifier", bundle_id),
            ("CFBundleDisplayName", app_name),
            ("CFBundleName", app_name),
        ):
            subprocess.run(
                [buddy, "-c", f"Set :{key} {value}", str(plist)], check=False
            )
        subprocess.run(
            [buddy, "-c", "Delete :UISupportedInterfaceOrientations", str(plist)],
            check=False,
        )
        subprocess.run(
            [buddy, "-c", "Add :UISupportedInterfaceOrientations array", str(plist)],
            check=False,
        )
        for value in (
            "UIInterfaceOrientationLandscapeLeft",
            "UIInterfaceOrientationLandscapeRight",
        ):
            subprocess.run(
                [
                    buddy,
                    "-c",
                    f"Add :UISupportedInterfaceOrientations: string {value}",
                    str(plist),
                ],
                check=False,
            )

        # 診断ログ (Documents/beatica.log) を Files アプリから取り出せるように
        with plist.open("rb") as f:
            info = plistlib.load(f)
        info["UIFileSharingEnabled"] = True
        info["LSSupportsOpeningDocumentsInPlace"] = True
        # Assets.xcassets/AppIcon.appiconset をホーム画面アイコンとして使う
        info["CFBundleIconName"] = "AppIcon"
        # 譜面画像を写真アルバムへ保存するときの権限説明
        info["NSPhotoLibraryAddUsageDescription"] = (
            "譜面画像を写真アルバムに保存するために使用します。"
        )
        with plist.open("wb") as f:
            plistlib.dump(info, f)

    # 実機(iphoneos)向けにアドホック署名でビルド（サイドロ−ド前提）
    build_dir = ROOT / "dist" / "ios"
    build_dir.mkdir(parents=True, exist_ok=True)
    xcodebuild = shutil.which("xcodebuild") or "xcodebuild"
    result = subprocess.run(
        [
            xcodebuild,
            "-project",
            str(project),
            "-scheme",
            app_name,
            "-configuration",
            "Debug",
            "-sdk",
            "iphoneos",
            "-derivedDataPath",
            str(build_dir),
            "CODE_SIGN_IDENTITY=-",
            "CODE_SIGNING_ALLOWED=NO",
            "CODE_SIGNING_REQUIRED=NO",
            "EXPANDED_CODE_SIGN_IDENTITY=-",
            "EXPANDED_CODE_SIGN_IDENTITY_NAME=-",
            "build",
        ],
        check=False,
        cwd=ROOT,
    )
    if result.returncode != 0:
        raise SystemExit(f"[IOS] xcodebuild failed ({result.returncode})")

    app_bundles = sorted(
        build_dir.glob(f"Build/Products/Debug-iphoneos/{app_name}.app")
    )
    if not app_bundles:
        raise RuntimeError("[IOS] .app が見つかりませんでした")
    app_bundle = app_bundles[0]

    # アイコンが実際にアセットカタログからコンパイルされたか確認する。
    # pyside6-ios-deploy は ASSETCATALOG_COMPILER_APPICON_NAME を設定するだけで
    # Assets.xcassets を作らないため、ここが無いとホーム画面が既定アイコンになる。
    if not (app_bundle / "Assets.car").is_file():
        raise RuntimeError("[IOS] Assets.car が生成されていません（アイコン未設定）")
    with (app_bundle / "Info.plist").open("rb") as f:
        built_info = plistlib.load(f)
    if built_info.get("CFBundleIconName") != "AppIcon":
        raise RuntimeError("[IOS] Info.plist に CFBundleIconName がありません")

    # Payload/ で包んで IPA（zip）にする
    payload = build_dir / "Payload"
    shutil.rmtree(payload, ignore_errors=True)
    payload.mkdir(parents=True)
    shutil.copytree(app_bundle, payload / app_bundle.name)

    # Qtのビルド中間生成物を除去
    app_payload = payload / app_bundle.name

    for directory in list(app_payload.rglob("objects-Release")):
        if directory.is_dir():
            shutil.rmtree(directory)

    for obj in app_payload.rglob("*.o"):
        if obj.is_file():
            obj.unlink()

    # 不要なファイルを除去して IPA を軽量化する。
    # Qt は実行ファイルへ静的リンクされている（Qt への動的依存は無い）ため、
    # packages 配下の静的 Qt フレームワークやヘッダ、Python のテストスイートは
    # 不要。これらを残すとサイドロ−ド時に「QtQuick.framework が保存できない」
    # 等の展開/署名エラーや容量超過を招くことがある。
    for pattern in (
        "python/lib/python*/test",
        "python/lib/python*/idlelib",
        "python/lib/python*/tkinter",
        "python/lib/python*/turtledemo",
        "packages/PySide6/Qt/lib",
        "packages/PySide6/Qt/include",
        "packages/PySide6/Qt/libexec",
    ):
        for path in app_payload.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.is_file():
                path.unlink()

    for prl in app_payload.rglob("*.prl"):
        if prl.is_file():
            prl.unlink()

    ipa = ROOT / "dist" / f"{app_name}.ipa"
    if ipa.exists():
        ipa.unlink()
    with zipfile.ZipFile(ipa, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(payload.rglob("*")):
            zf.write(path, path.relative_to(payload.parent))
    print(f"[IOS] wrote {ipa} ({ipa.stat().st_size} bytes)")


def main():
    target = os.environ.get("BUILD_TARGET", "").strip().lower()

    config = configparser.ConfigParser()
    if not config.read(CONFIG_PATH, encoding="utf-8"):
        raise FileNotFoundError(CONFIG_PATH)

    if target == "ios":
        build_ios(config)
        return

    if target == "android":
        import urllib.request

        icon_path = ROOT / "res" / "icon.png"
        if not icon_path.is_file():
            raise FileNotFoundError(icon_path)
        config.set("app", "icon", str(icon_path.resolve()))
        with CONFIG_PATH.open("w", encoding="utf-8") as f:
            config.write(f)

        arch = os.environ.get("BUILD_ARCH", "aarch64")
        import PySide6

        version = PySide6.__version__
        base = "https://download.qt.io/official_releases/QtForPython"

        def download(url: str, dest: Path) -> bool:
            try:
                print(f"[ANDROID] Downloading {url}")
                urllib.request.urlretrieve(url, dest)
                return True
            except Exception as e:  # noqa: BLE001
                print(f"[ANDROID] Failed to download {url}: {e}")
                return False

        # PySide6 / shiboken6 のAndroid wheelを取得（cpタグは候補を順に試す）
        wheel_pyside = wheel_shiboken = None
        for tag in ("cp310-abi3", "cp311-cp311", "cp39-abi3"):
            pyside_name = f"pyside6-{version}-{version}-{tag}-android_{arch}.whl"
            shiboken_name = f"shiboken6-{version}-{version}-{tag}-android_{arch}.whl"
            pyside_ok = download(f"{base}/pyside6/{pyside_name}", ROOT / pyside_name)
            shiboken_ok = download(
                f"{base}/shiboken6/{shiboken_name}", ROOT / shiboken_name
            )
            if pyside_ok and shiboken_ok:
                wheel_pyside = str(ROOT / pyside_name)
                wheel_shiboken = str(ROOT / shiboken_name)
                break

        for wheel in (wheel_pyside, wheel_shiboken):
            if not wheel:
                continue

            print(f"\n[ANDROID DEBUG] Inspecting {wheel}")

            with zipfile.ZipFile(wheel) as z:
                for entry in z.namelist():
                    if ".so" in entry and (
                        "plugin" in entry.lower()
                        or "avcodec" in entry.lower()
                        or "avformat" in entry.lower()
                        or "avutil" in entry.lower()
                    ):
                        print(f"[ANDROID DEBUG] {entry}")

        # pyside6-android-deploy を必ず使う（buildozerは使わない）。
        # 6.12.0 の FFmpeg ライブラリ名の不具合 (PYSIDE-3501) を避けるため
        # ラッパー経由で起動する。
        import sys

        cmd = [
            sys.executable,
            str(ROOT / "build_scripts" / "android_deploy_patched.py"),
            "-c",
            str(CONFIG_PATH),
        ]
        # pyside6-android-deploy hardcodes app.requirements, so the app's own
        # pure Python dependencies have to be appended by the wrapper.
        env = os.environ.copy()
        env["BEATiCA_ANDROID_REQUIREMENTS"] = ANDROID_REQUIREMENTS
        env["BEATiCA_ANDROID_INCLUDE_EXTS"] = ANDROID_INCLUDE_EXTS
        env["BEATiCA_ANDROID_PERMISSIONS"] = ANDROID_PERMISSIONS
        env["BEATiCA_ANDROID_ORIENTATION"] = ANDROID_ORIENTATION
        env["BEATiCA_ANDROID_PACKAGE_ID"] = PACKAGE_ID
        if wheel_pyside:
            cmd += ["--wheel-pyside", wheel_pyside]
        if wheel_shiboken:
            cmd += ["--wheel-shiboken", wheel_shiboken]
        # SDK/NDKが環境変数にあれば明示的に渡す（build-tools入りSDK）
        sdk_path = os.environ.get("ANDROID_SDK_ROOT")
        ndk_path = os.environ.get("ANDROID_NDK_HOME")
        if sdk_path:
            cmd += ["--sdk-path", sdk_path]
        if ndk_path:
            cmd += ["--ndk-path", ndk_path]
        # NDK API レベルは buildozer.spec / 環境変数 (ANDROIDMINAPI) 側で制御
        result = subprocess.run(cmd, check=False, cwd=ROOT, env=env)
        # 終了コード、または成果物(apk/aab)が無ければ失敗扱い
        import glob

        produced = glob.glob(str(ROOT / "dist" / "*.apk")) + glob.glob(
            str(ROOT / "dist" / "*.aab")
        )
        if result.returncode != 0 or not produced:
            print(
                f"[ANDROID] failed (code {result.returncode}, apk/aab={len(produced)})"
            )
            sys.exit(1)
        for apk in glob.glob(str(ROOT / "dist" / "*.apk")):
            verify_android_apk(Path(apk))
        return

    system = platform.system()
    icon = ICONS.get(system)
    if icon is None:
        raise RuntimeError(f"Unsupported platform: {system}")

    icon_path = ROOT / icon
    if not icon_path.is_file():
        raise FileNotFoundError(icon_path)

    config.set("app", "icon", str(icon_path.resolve()))

    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        config.write(f)

    result = subprocess.run(
        ["pyside6-deploy", "-c", str(CONFIG_PATH)],
        check=False,
        cwd=ROOT,
    )
    if result.returncode != 0:
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
