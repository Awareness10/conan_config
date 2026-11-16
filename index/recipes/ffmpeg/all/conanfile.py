import glob
import os
import re
import shlex

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.build import cross_building
from conan.tools.env import Environment, VirtualBuildEnv
from conan.tools.files import copy, get, load, rmdir, save
from conan.tools.gnu import AutotoolsToolchain, PkgConfigDeps
from conan.tools.layout import basic_layout

required_conan_version = ">=2.4"

# Libraries in build order, with the FFmpeg libraries each one links.
COMPONENTS = {
    "avutil": [],
    "swresample": ["avutil"],
    "swscale": ["avutil"],
    "avcodec": ["swresample", "avutil"],
    "avformat": ["avcodec", "swresample", "avutil"],
    "avfilter": ["avformat", "avcodec", "swscale", "swresample", "avutil"],
}

# Conan arch -> FFmpeg --arch, for cross builds.
ARCHS = {"x86_64": "x86_64", "x86": "x86", "armv8": "aarch64", "armv7": "arm"}


class FFmpegConan(ConanFile):
    """FFmpeg's libraries, LGPL only and self-contained.

    The license is fixed: there are no options for GPL parts (x264, x265) or
    non-free ones (fdk-aac), so the package is always LGPL-2.1-or-later. configure
    runs with --disable-autodetect, so nothing turns on because a library happens
    to be installed on the build machine (ALSA, VA-API, X11, SDL, iconv, ...). The
    only external libraries are zlib (with_zlib) and dav1d (with_dav1d, BSD-2-Clause,
    so the license stays LGPL). FFmpeg's own codecs cover H.264, HEVC, VP8/9, AAC,
    MP3, Opus, Vorbis and more. Its own AV1 decoder only works through hardware
    acceleration: with_dav1d adds software AV1 decoding (libdav1d).

    Built: avutil, swresample, swscale, avcodec, avformat, avfilter. avdevice (needs
    system capture/output libraries) isn't. programs adds the ffmpeg and ffprobe
    command-line tools (not ffplay, which needs SDL), e.g. for the psnr/ssim filters.
    They get an $ORIGIN/../lib RPATH. Consumers' run environments (VirtualRunEnv) only
    put them on PATH with shared=True: a static library isn't a run dependency.
    """

    name = "ffmpeg"
    description = "FFmpeg libraries (LGPL): codecs, formats, filters, resampling"
    license = "LGPL-2.1-or-later"
    homepage = "https://ffmpeg.org"
    url = "https://github.com/Awareness10/conan_config"
    topics = ("ffmpeg", "multimedia", "codec", "video", "audio")
    package_type = "library"
    settings = "os", "arch", "compiler", "build_type"
    languages = "C"
    # No fPIC option: always built with --enable-pic, so the static libraries can
    # go into shared objects (e.g. a GStreamer plugin).
    options = {  # noqa: RUF012 - Conan reads these class attributes
        "shared": [True, False],
        "with_zlib": [True, False],
        "with_dav1d": [True, False],
        "with_asm": [True, False],
        "programs": [True, False],
    }
    default_options = {  # noqa: RUF012
        "shared": False,
        "with_zlib": True,
        "with_dav1d": False,
        "with_asm": True,
        "programs": False,
    }

    def layout(self):
        basic_layout(self, src_folder="src")

    def requirements(self):
        if self.options.with_zlib:
            self.requires("zlib/[>=1.2.11 <2]")
        if self.options.with_dav1d:
            self.requires("dav1d/[>=1.0 <2]")  # index/recipes/dav1d

    def build_requirements(self):
        if self.options.with_asm and str(self.settings.arch) in ("x86_64", "x86"):
            self.tool_requires("nasm/[>=2.14 <3]")  # FFmpeg's x86 assembly
        if self.options.with_dav1d:
            self.tool_requires("pkgconf/[>=2.1 <4]")  # configure finds dav1d with it

    def validate(self):
        if self.settings.os != "Linux":
            raise ConanInvalidConfiguration(f"{self.ref} is only set up for Linux")
        if cross_building(self) and str(self.settings.arch) not in ARCHS:
            raise ConanInvalidConfiguration(
                f"{self.ref}: no FFmpeg --arch for arch={self.settings.arch}"
            )

    def source(self):
        get(self, **self.conan_data["sources"][self.version], strip_root=True)

    def _tool(self, env, name, default):
        """A tool from the profile ([buildenv] or compiler_executables), or default."""
        if name == "CC":
            cc = self.conf.get("tools.build:compiler_executables", default={}).get("c")
            if cc:
                return cc
        return env.get(name) or default

    def generate(self):
        # nasm and the profile's [buildenv]. Creating it here turns off Conan's
        # automatic conanbuild.sh, so it's generated explicitly.
        build_env = VirtualBuildEnv(self)
        build_env.generate()
        env = build_env.vars()
        # pkg-config (only used for dav1d) sees Conan's .pc files and nothing else.
        PkgConfigDeps(self).generate()
        pc_env = Environment()
        pc_env.define_path("PKG_CONFIG_LIBDIR", self.generators_folder)
        pc_env.unset("PKG_CONFIG_PATH")
        pc_env.vars(self, scope="build").save_script("conan_pkg_config")
        # For the profile's flags (tools.build:cflags, sysroot, -m64, ...). FFmpeg
        # adds its own optimization and warning flags.
        at = AutotoolsToolchain(self)
        cflags = at.cflags + [f"-D{d}" for d in at.defines]
        ldflags = at.ldflags
        if self.options.with_zlib:
            zlib = self.dependencies["zlib"].cpp_info.aggregated_components()
            cflags += [f"-I{d}" for d in zlib.includedirs]
            ldflags += [f"-L{d}" for d in zlib.libdirs]

        shared = bool(self.options.shared)
        args = [
            "--prefix=/",  # installed with DESTDIR=package_folder
            "--disable-autodetect",
            "--disable-gpl",
            "--disable-nonfree",
            "--disable-version3",
            "--disable-programs",  # then ffmpeg/ffprobe below, with programs
            "--disable-doc",
            "--disable-avdevice",
            "--enable-pic",
            f"--{'enable' if shared else 'disable'}-shared",
            f"--{'disable' if shared else 'enable'}-static",
            f"--{'enable' if self.options.with_zlib else 'disable'}-zlib",
            f"--{'enable' if self.options.with_dav1d else 'disable'}-libdav1d",
            f"--cc={self._tool(env, 'CC', 'cc')}",
            f"--ar={self._tool(env, 'AR', 'ar')}",
            f"--nm={self._tool(env, 'NM', 'nm')}",
            f"--ranlib={self._tool(env, 'RANLIB', 'ranlib')}",
            f"--strip={self._tool(env, 'STRIP', 'strip')}",
            f"--extra-cflags={' '.join(cflags)}",
            f"--extra-ldflags={' '.join(ldflags)}",
        ]
        if self.options.with_dav1d:
            args.append("--pkg-config=pkgconf")
        if self.options.programs:
            args += ["--enable-ffmpeg", "--enable-ffprobe"]
            if shared:
                # The programs find this package's libraries, not a system FFmpeg
                # with the same sonames. Three rounds of expansion: configure's eval
                # (\$ -> $), make ($$ -> $), the shell (kept by the single quotes).
                args.append(r"--extra-ldexeflags=-Wl,-rpath,'\$\$ORIGIN/../lib'")
        if not self.options.with_asm:
            args.append("--disable-asm")
        if self.settings.build_type == "Debug":
            args += ["--disable-optimizations", "--disable-stripping"]
        else:
            args.append("--disable-debug")
        if cross_building(self):
            args += [
                "--enable-cross-compile",
                f"--arch={ARCHS[str(self.settings.arch)]}",
                "--target-os=linux",
            ]
            sysroot = self.conf.get("tools.build:sysroot")
            if sysroot:
                args.append(f"--sysroot={sysroot}")
        save(
            self,
            os.path.join(self.generators_folder, "configure_args"),
            shlex.join(args),
        )

    def build(self):
        args = load(self, os.path.join(self.generators_folder, "configure_args"))
        configure = os.path.join(self.source_folder, "configure")
        self.run(f"{shlex.quote(configure)} {args}")
        jobs = self.conf.get("tools.build:jobs", default=os.cpu_count())
        self.run(f"make -j{jobs}")

    def package(self):
        copy(
            self,
            "COPYING.LGPLv2.1",
            self.source_folder,
            os.path.join(self.package_folder, "licenses"),
        )
        copy(
            self,
            "LICENSE.md",
            self.source_folder,
            os.path.join(self.package_folder, "licenses"),
        )
        self.run(f"make install DESTDIR={shlex.quote(self.package_folder)}")
        # Conan generates the .pc files; examples aren't needed.
        rmdir(self, os.path.join(self.package_folder, "lib", "pkgconfig"))
        rmdir(self, os.path.join(self.package_folder, "share"))

    def _lib_version(self, name):
        """libavcodec's own version (e.g. 63.1.102), from its installed headers.

        Each library has one, separate from FFmpeg's release number, and consumers
        check it: gst-libav needs libavcodec >= 58.18.100.
        """
        headers = os.path.join(
            self.package_folder, "include", f"lib{name}", "version*.h"
        )
        text = "".join(load(self, h) for h in sorted(glob.glob(headers)))
        parts = [
            re.search(rf"#define LIB{name.upper()}_VERSION_{p}\s+(\d+)", text)
            for p in ("MAJOR", "MINOR", "MICRO")
        ]
        return ".".join(m[1] for m in parts) if all(parts) else None

    def package_info(self):
        self.cpp_info.set_property("cmake_file_name", "FFmpeg")
        for name, requires in COMPONENTS.items():
            comp = self.cpp_info.components[name]
            comp.set_property("pkg_config_name", f"lib{name}")
            # The .pc Version: field; Conan would write the package version (9.0.2).
            if version := self._lib_version(name):
                comp.set_property("component_version", version)
            comp.set_property("cmake_target_name", f"FFmpeg::{name}")
            comp.libs = [name]
            comp.requires = list(requires)
            comp.system_libs = ["m", "pthread"]
            if self.options.with_zlib and name in ("avcodec", "avformat"):
                comp.requires.append("zlib::zlib")
            if self.options.with_dav1d and name == "avcodec":
                comp.requires.append("dav1d::dav1d")
