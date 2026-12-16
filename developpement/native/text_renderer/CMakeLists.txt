add_library(cutdeck_text_renderer SHARED
    src/cutdeck_text_renderer.cpp
    cutdeck_text_renderer.def
)

target_link_libraries(cutdeck_text_renderer PRIVATE
    d2d1
    d3d11
    dwrite
    dxgi
    ole32
    windowscodecs
)

target_include_directories(cutdeck_text_renderer
    PUBLIC
        ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_compile_features(cutdeck_text_renderer PRIVATE cxx_std_20)
target_compile_definitions(cutdeck_text_renderer PRIVATE
    CUTDECK_TEXT_RENDERER_BUILD=1
    WIN32_LEAN_AND_MEAN=1
    NOMINMAX=1
    UNICODE=1
    _UNICODE=1
    WINVER=0x0A00
    _WIN32_WINNT=0x0A00
)

target_compile_options(cutdeck_text_renderer PRIVATE
    /W4
    /WX
    /permissive-
    /EHsc
    /utf-8
    /Z7
    /Brepro
    /guard:cf
)

target_link_options(cutdeck_text_renderer PRIVATE
    /Brepro
    /guard:cf
    /INCREMENTAL:NO
)

set_target_properties(cutdeck_text_renderer PROPERTIES
    OUTPUT_NAME "cutdeck_text_renderer"
    PREFIX ""
    SUFFIX ".dll"
    PDB_NAME "cutdeck_text_renderer"
    ARCHIVE_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/lib"
    LIBRARY_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin"
)

if(BUILD_TESTING)
    add_executable(cutdeck_text_renderer_validation
        tests/cutdeck_text_renderer_validation.cpp
    )
    target_compile_features(cutdeck_text_renderer_validation PRIVATE cxx_std_20)
    target_compile_options(cutdeck_text_renderer_validation PRIVATE
        /W4 /WX /permissive- /EHsc /utf-8 /Z7 /Brepro /guard:cf
    )
    target_link_options(cutdeck_text_renderer_validation PRIVATE
        /Brepro /guard:cf /INCREMENTAL:NO
    )
    target_link_libraries(cutdeck_text_renderer_validation PRIVATE
        cutdeck_text_renderer
        psapi
    )
    set_target_properties(cutdeck_text_renderer_validation PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin"
    )
    file(MAKE_DIRECTORY "${CMAKE_BINARY_DIR}/reference-images")
    add_test(
        NAME cutdeck_text_renderer_validation
        COMMAND cutdeck_text_renderer_validation
            "${CMAKE_BINARY_DIR}/reference-images"
            "${CMAKE_SOURCE_DIR}/resources/fonts"
    )
endif()
