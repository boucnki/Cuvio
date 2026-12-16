cmake_minimum_required(VERSION 3.25)

project(CutDeckNative LANGUAGES CXX)

if(NOT WIN32 OR NOT MSVC)
    message(FATAL_ERROR "CutDeck native components require Windows and MSVC.")
endif()

include(CTest)

add_subdirectory(native/text_renderer)
