"""Run pyside6-android-deploy with the PYSIDE-3501 workaround.

PySide6 6.12.0's Android dependency XML lists the FFmpeg libraries with an
ABI suffix (for example ``libavcodec_arm64-v8a.so``), but the wheel ships
them without it (``libavcodec.so``).  pyside6-android-deploy passes those
suffixed names to python-for-android's ``--load-local-libs``, so the
generated ``libs.xml`` makes QtLoader eagerly load files that do not exist
in the APK.  The app then aborts before Python starts.

Keep only local libs whose suffixed name really exists in the wheel.  The
unsuffixed FFmpeg libraries are still packaged by the PySide6 recipe and are
loaded through the FFmpeg plugin's DT_NEEDED entries, so nothing is lost.

The wrapper also appends the pure Python requirements listed in
``BEATiCA_ANDROID_REQUIREMENTS`` to buildozer's ``app.requirements``, because
pyside6-android-deploy hardcodes ``python3,shiboken6,PySide6`` and would
otherwise ship an APK without the app's own dependencies.  For the same reason
``BEATiCA_ANDROID_INCLUDE_EXTS`` extends ``app.source.include_exts``, which
defaults to ``py,png,jpg,kv,atlas`` and silently drops files such as
``assets/sounds/*.wav``.  ``BEATiCA_ANDROID_ORIENTATION`` overrides
``app.orientation``, which buildozer defaults to ``portrait``.
``BEATiCA_ANDROID_PACKAGE_ID`` overrides the generated package id.

This wrapper can be removed once the host PySide6 includes the upstream fix
(6.12.1 and later).
"""

from __future__ import annotations

import os
import runpy
import sys
from pathlib import Path

import PySide6

scripts_dir = Path(PySide6.__file__).parent / "scripts"
sys.path.insert(0, str(scripts_dir))

from deploy_lib.android.android_config import AndroidConfig  # ty: ignore[import-not-found]
from deploy_lib.android.buildozer import BuildozerConfig  # ty: ignore[import-not-found]


def _install_workaround() -> None:
    if getattr(AndroidConfig, "_pyside3501_workaround", False):
        return

    original_find_local_libs = AndroidConfig._find_local_libs

    def find_local_libs(self):
        local_libs, plugins = original_find_local_libs(self)
        resolved = []
        for lib in local_libs:
            suffixed = self.qt_libs_path / f"lib{lib}_{self.arch}.so"
            unsuffixed = self.qt_libs_path / f"lib{lib}.so"
            if not suffixed.exists() and unsuffixed.exists():
                # p4a turns every --load-local-libs entry into
                # lib<name>_<arch>.so, which is not the name in the wheel.
                # Skipping it keeps it out of libs.xml; the linker will
                # still resolve it when the FFmpeg plugin is loaded.
                continue
            resolved.append(lib)
        return resolved, plugins

    AndroidConfig._find_local_libs = find_local_libs
    AndroidConfig._pyside3501_workaround = True


def _install_requirements_workaround() -> None:
    if getattr(BuildozerConfig, "_extra_requirements_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        extra = [
            requirement.strip()
            for requirement in os.environ.get("BEATiCA_ANDROID_REQUIREMENTS", "").split(
                ","
            )
            if requirement.strip()
        ]
        if not extra:
            return
        current = self.get_value("app", "requirements", ignore_fail=True) or ""
        merged = list(
            dict.fromkeys(
                [item.strip() for item in current.split(",") if item.strip()] + extra
            )
        )
        self.set_value("app", "requirements", ",".join(merged))
        # BuildozerConfig writes the spec file at the end of __init__; rewrite it
        # so the extra requirements reach buildozer.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._extra_requirements_workaround = True


def _install_include_exts_workaround() -> None:
    if getattr(BuildozerConfig, "_extra_include_exts_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        extra = [
            extension.strip().lstrip(".")
            for extension in os.environ.get("BEATiCA_ANDROID_INCLUDE_EXTS", "").split(
                ","
            )
            if extension.strip()
        ]
        if not extra:
            return
        current = self.get_value("app", "source.include_exts", ignore_fail=True) or ""
        merged = list(
            dict.fromkeys(
                [item.strip() for item in current.split(",") if item.strip()] + extra
            )
        )
        self.set_value("app", "source.include_exts", ",".join(merged))
        # BuildozerConfig writes the spec file at the end of __init__; rewrite it
        # so the extra extensions reach buildozer.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._extra_include_exts_workaround = True


def _install_permissions_workaround() -> None:
    if getattr(BuildozerConfig, "_permissions_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        extra = [
            permission.strip()
            for permission in os.environ.get(
                "BEATiCA_ANDROID_PERMISSIONS", ""
            ).split(",")
            if permission.strip()
        ]
        if not extra:
            return
        current = (
            self.get_value("app", "android.permissions", ignore_fail=True) or ""
        )
        merged = list(
            dict.fromkeys(
                [item.strip() for item in current.split(",") if item.strip()] + extra
            )
        )
        self.set_value("app", "android.permissions", ",".join(merged))
        # BuildozerConfig writes the spec file at the end of __init__; rewrite it
        # so the extra permissions reach buildozer.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._permissions_workaround = True


def _install_orientation_workaround() -> None:
    if getattr(BuildozerConfig, "_orientation_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        orientation = os.environ.get("BEATiCA_ANDROID_ORIENTATION", "").strip()
        if not orientation:
            return
        # buildozer defaults to portrait, which is wrong for a chart editor.
        self.set_value("app", "orientation", orientation)
        # BuildozerConfig writes the spec file at the end of __init__; rewrite it
        # so the orientation reaches buildozer.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._orientation_workaround = True


def _install_package_workaround() -> None:
    if getattr(BuildozerConfig, "_package_id_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        package_id = os.environ.get("BEATiCA_ANDROID_PACKAGE_ID", "").strip()
        if not package_id:
            return
        # buildozer は domain と name を繋いで package を作る
        domain, _, name = package_id.rpartition(".")
        if not domain:
            return
        self.set_value("app", "package.domain", domain)
        self.set_value("app", "package.name", name)
        # BuildozerConfig writes the spec file at the end of __init__; rewrite it
        # so the package id reaches buildozer.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._package_id_workaround = True


def _install_buildtools_rc_workaround() -> None:
    """Stop buildozer from upgrading build-tools to a removed RC.

    buildozer 1.6.0 picks the highest available build-tools version with
    ``sorted(...)[-1]`` and does not filter out release candidates.  When the
    newest entry in the SDK repository is an ``*rc1`` build that Google has
    since removed, ``sdkmanager install build-tools;<ver>`` fails with
    "Failed to find package" and aborts the whole build.

    buildozer runs as a subprocess (``python -m buildozer``), so patching the
    ``TargetAndroid`` class in this process has no effect.  Instead set
    ``android.skip_update = True`` in the generated spec: the CI workflow
    already pre-installs every required component (platform-tools,
    platforms;android-35, build-tools;35.0.0 and the NDK), so buildozer can
    safely skip its own SDK update and use the installed build-tools.
    """
    if getattr(BuildozerConfig, "_skip_update_workaround", False):
        return

    original_init = BuildozerConfig.__init__

    def __init__(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        # buildozer の SDK 自動更新を抑止し、削除済み RC の
        # build-tools を取得しようとして失敗するのを防ぐ。
        self.set_value("app", "android.skip_update", "True")
        # BuildozerConfig writes the spec file at the end of __init__; rewrite
        # it so the flag reaches the buildozer subprocess.
        self.update_config()

    BuildozerConfig.__init__ = __init__
    BuildozerConfig._skip_update_workaround = True


def _install_selective_qtlibs_workaround() -> None:
    """Bundle only the Qt native libraries the app actually uses.

    PySide6's p4a recipe copies the *entire* ``PySide6/Qt/lib`` directory
    (``shutil.copytree``), so the APK ends up carrying ~80 MB of unused Qt
    libraries (Quick, Qml, Designer, Pdf, ShaderTools, 3D, Graphs, Charts,
    QuickControls2, ...).  The app only needs the modules in ``qt_modules``.

    The module list must match what python-for-android writes to the
    ``qt_libs`` resource: QtLoader eagerly loads every entry in ``qt_libs``
    (plus their dependencies) before Python starts, so dropping one (for
    example ``libQt6Network`` when QtMultimedia depends on it) makes the app
    abort at launch.  ``create_recipe`` receives that same list as
    ``qt_modules``, so derive the kept libraries from it instead of
    hardcoding a subset.

    Wrap ``create_recipe`` so that, right after it renders the recipe, the
    ``copytree`` call is rewritten to copy only the needed Qt6 modules (plus
    every non-Qt6 shared library, e.g. ``libc++_shared``/``libcrypto``, which
    are kept as-is to avoid dropping a transitive dependency).
    """
    import deploy_lib.android.android_config as _ac

    if getattr(_ac, "_beatica_selective_qtlibs", False):
        return

    original_create_recipe = _ac.create_recipe

    def create_recipe(*args, **kwargs):
        original_create_recipe(*args, **kwargs)
        generated = kwargs.get("generated_files_path")
        component = kwargs.get("component") or ""
        if not generated or "PySide" not in component:
            return
        # p4a also loads these modules' native libraries from QtLoader, so
        # every one of them must stay in the APK.
        qt_modules = kwargs.get("qt_modules") or (
            "Core",
            "Gui",
            "Widgets",
            "Multimedia",
            "Network",
            "Concurrent",
        )
        keep = tuple(sorted({str(module) for module in qt_modules if module}))
        if not keep:
            return
        recipe_file = Path(generated) / "recipes" / component / "__init__.py"
        try:
            text = recipe_file.read_text(encoding="utf-8")
        except OSError:
            return
        needle = (
            "        shutil.copytree(lib_dir, "
            "self.ctx.get_libs_dir(arch.arch), dirs_exist_ok=True)\n"
        )
        if needle not in text:
            return
        replacement = (
            f"        _keep = {keep!r}\n"
            "        _dest = Path(self.ctx.get_libs_dir(arch.arch))\n"
            "        for _f in lib_dir.iterdir():\n"
            "            if not _f.name.startswith('libQt6') or any(\n"
            "                _f.name.startswith('libQt6' + _m + '_') for _m in _keep\n"
            "            ):\n"
            "                shutil.copyfile(_f, _dest / _f.name)\n"
        )
        recipe_file.write_text(text.replace(needle, replacement), encoding="utf-8")

    _ac.create_recipe = create_recipe
    _ac._beatica_selective_qtlibs = True


_install_workaround()
_install_requirements_workaround()
_install_include_exts_workaround()
_install_permissions_workaround()
_install_orientation_workaround()
_install_package_workaround()
_install_buildtools_rc_workaround()
_install_selective_qtlibs_workaround()

runpy.run_path(str(scripts_dir / "android_deploy.py"), run_name="__main__")
