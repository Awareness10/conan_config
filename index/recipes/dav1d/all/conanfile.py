import os

from conan import ConanFile
from conan.errors import ConanInvalidConfiguration
from conan.tools.files import copy, get, rmdir
from conan.tools.layout import basic_layout
from conan.tools.meson import Meson, MesonToolchain

required_conan_version = ">=2.4"


class Dav1dConan(ConanFile):
    """dav1d, VideoLAN's AV1 decoder (BSD-2-Clause), built with its own Meson build.

    FFmpeg uses it for software AV1 decoding (ffmpeg/*:with_dav1d=True): FFmpeg's
    own AV1 decoder only works through hardware acceleration. The library needs
    nothing but libc, libm and threads. The dav1d CLI, tests and examples aren't
    built.
    """

    name = "dav1d"
    description = "AV1 cross-platform decoder, open-source, and focused on speed"
    license = "BSD-2-Clause"
    homepage = "https://code.videolan.org/videolan/dav1d"
    url = "https://github.com/Awareness10/conan_config"
    topics = ("av1", "decoder", "video", "codec")
    package_type = "library"
    settings = "os", "arch", "compiler", "build_type"
    languages = "C"
    # No fPIC option: Meson builds the static library position-independent
    # (b_staticpic defaults to true), so it can go into shared objects.
    options = {  # noqa: RUF012 - Conan reads these class attributes
        "shared": [True, False],
        "with_asm": [True, False],
        "bitdepth_8": [True, False],
        "bitdepth_16": [True, False],  # 10- and 12-bit video
    }
    default_options = {  # noqa: RUF012
        "shared": False,
        "with_asm": True,
        "bitdepth_8": True,
        "bitdepth_16": True,
    }

    def layout(self):
        basic_layout(self, src_folder="src")

    def build_requirements(self):
        self.tool_requires("meson/[>=1.4 <2]")
        if self.options.with_asm and str(self.settings.arch) in ("x86_64", "x86"):
            self.tool_requires("nasm/[>=2.14 <3]")

    def validate(self):
        if self.settings.os != "Linux":
            raise ConanInvalidConfiguration(f"{self.ref} is only set up for Linux")
        if not (self.options.bitdepth_8 or self.options.bitdepth_16):
            raise ConanInvalidConfiguration(
                f"{self.ref} needs bitdepth_8 and/or bitdepth_16"
            )

    def source(self):
        get(self, **self.conan_data["sources"][self.version], strip_root=True)

    def generate(self):
        tc = MesonToolchain(self)
        tc.project_options.update(
            {
                "auto_features": "disabled",
                "enable_asm": bool(self.options.with_asm),
                "enable_tools": False,
                "enable_tests": False,
                "enable_examples": False,
                "enable_docs": False,
                "bitdepths": [
                    b
                    for b, on in (
                        ("8", self.options.bitdepth_8),
                        ("16", self.options.bitdepth_16),
                    )
                    if on
                ],
            }
        )
        tc.generate()

    def build(self):
        meson = Meson(self)
        meson.configure()
        meson.build()

    def package(self):
        copy(
            self,
            "COPYING",
            self.source_folder,
            os.path.join(self.package_folder, "licenses"),
        )
        Meson(self).install()
        # Conan generates the .pc file.
        rmdir(self, os.path.join(self.package_folder, "lib", "pkgconfig"))

    def package_info(self):
        self.cpp_info.set_property("pkg_config_name", "dav1d")
        self.cpp_info.set_property("cmake_file_name", "dav1d")
        self.cpp_info.set_property("cmake_target_name", "dav1d::dav1d")
        self.cpp_info.libs = ["dav1d"]
        self.cpp_info.system_libs = ["m", "pthread", "dl"]
