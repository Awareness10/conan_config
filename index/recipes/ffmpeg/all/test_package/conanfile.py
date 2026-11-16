import os
import re

from conan import ConanFile
from conan.errors import ConanException
from conan.tools.build import can_run
from conan.tools.cmake import CMake, cmake_layout
from conan.tools.files import load


class TestPackageConan(ConanFile):
    settings = "os", "arch", "compiler", "build_type"
    generators = "CMakeDeps", "CMakeToolchain", "PkgConfigDeps"
    test_type = "explicit"

    def requirements(self):
        self.requires(self.tested_reference_str)

    def layout(self):
        cmake_layout(self)

    def build(self):
        cmake = CMake(self)
        cmake.configure()
        cmake.build()

    def test(self):
        # pkg-config consumers (gst-libav) check libavcodec's own version, not 9.0.2.
        pc = load(self, os.path.join(self.generators_folder, "libavcodec.pc"))
        version = re.search(r"^Version: (\S+)", pc, re.MULTILINE)[1]
        self.output.info(f"libavcodec.pc version: {version}")
        if version == str(self.dependencies["ffmpeg"].ref.version):
            raise ConanException("libavcodec.pc has FFmpeg's version, not libavcodec's")
        if can_run(self):
            test = os.path.join(self.cpp.build.bindir, "test_package")
            dav1d = self.dependencies["ffmpeg"].options.with_dav1d
            self.run(f"{test} {dav1d}", env="conanrun")
            if self.dependencies["ffmpeg"].options.programs:
                # Without the run environment: the programs' RPATH has to find the
                # package's libraries (not a system FFmpeg with the same sonames).
                bindir = self.dependencies["ffmpeg"].cpp_info.bindirs[0]
                ffmpeg = os.path.join(bindir, "ffmpeg")
                self.run(f"{ffmpeg} -hide_banner -version", env=None)
                self.run(f"{ffmpeg} -hide_banner -h filter=ssim", env=None)
