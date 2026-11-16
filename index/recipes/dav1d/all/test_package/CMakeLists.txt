cmake_minimum_required(VERSION 3.18)
project(test_package LANGUAGES C)

find_package(dav1d REQUIRED CONFIG)

add_executable(test_package test_package.c)
target_link_libraries(test_package PRIVATE dav1d::dav1d)
