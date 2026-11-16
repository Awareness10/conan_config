cmake_minimum_required(VERSION 3.18)
project(test_package LANGUAGES C)

find_package(FFmpeg REQUIRED CONFIG)

add_executable(test_package test_package.c)
target_link_libraries(test_package PRIVATE FFmpeg::avcodec FFmpeg::avformat
                      FFmpeg::avfilter FFmpeg::swscale FFmpeg::swresample FFmpeg::avutil)
