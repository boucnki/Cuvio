#ifndef CUTDECK_TEXT_RENDERER_H
#define CUTDECK_TEXT_RENDERER_H

#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
#  if defined(CUTDECK_TEXT_RENDERER_BUILD)
#    define CDTR_API __declspec(dllexport)
#  else
#    define CDTR_API __declspec(dllimport)
#  endif
#  define CDTR_CALL __cdecl
#else
#  define CDTR_API
#  define CDTR_CALL
#endif

#ifdef __cplusplus
extern "C" {
#endif

#define CDTR_ABI_VERSION 1u

typedef struct cdtr_context cdtr_context;

typedef enum cdtr_result {
    CDTR_OK = 0,
    CDTR_ERROR_INVALID_ARGUMENT = 1,
    CDTR_ERROR_INCOMPATIBLE_ABI = 2,
    CDTR_ERROR_OUT_OF_MEMORY = 3,
    CDTR_ERROR_NOT_IMPLEMENTED = 4,
    CDTR_ERROR_RENDERER_UNAVAILABLE = 5,
    CDTR_ERROR_BUFFER_TOO_SMALL = 6,
    CDTR_ERROR_INTERNAL = 7
} cdtr_result;

typedef enum cdtr_capability_flag {
    CDTR_CAP_DIRECTWRITE = 1u << 0,
    CDTR_CAP_DIRECT2D_HARDWARE = 1u << 1,
    CDTR_CAP_WARP = 1u << 2,
    CDTR_CAP_WIC_CPU = 1u << 3,
    CDTR_CAP_VISUALS_V3 = 1u << 4,
    CDTR_CAP_BUNDLED_FONTS = 1u << 5
} cdtr_capability_flag;

typedef enum cdtr_context_flag {
    CDTR_CONTEXT_PREFER_WARP = 1u << 0,
    CDTR_CONTEXT_FORCE_CPU = 1u << 1,
    CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS = 1u << 2
} cdtr_context_flag;

typedef enum cdtr_backend {
    CDTR_BACKEND_UNKNOWN = 0,
    CDTR_BACKEND_WIC_CPU = 1,
    CDTR_BACKEND_D3D11_WARP = 2
} cdtr_backend;

typedef enum cdtr_text_alignment {
    CDTR_ALIGN_LEADING = 0,
    CDTR_ALIGN_CENTER = 1,
    CDTR_ALIGN_TRAILING = 2
} cdtr_text_alignment;

typedef struct cdtr_capabilities {
    uint32_t struct_size;
    uint32_t abi_version;
    uint32_t flags;
    uint32_t reserved;
} cdtr_capabilities;

typedef struct cdtr_context_options {
    uint32_t struct_size;
    uint32_t requested_abi_version;
    uint32_t flags;
    uint32_t reserved;
    /* ABI-1 append-only extension introduced by CutDeck 0.4.7.6.1. */
    const char* font_directory_utf8;
} cdtr_context_options;

typedef struct cdtr_color_rgba32f {
    float red;
    float green;
    float blue;
    float alpha;
} cdtr_color_rgba32f;

typedef struct cdtr_text_style {
    uint32_t struct_size;
    const char* font_family_utf8;
    float font_size_px;
    uint16_t font_weight;
    uint8_t italic;
    uint8_t alignment;
    float opacity;
    cdtr_color_rgba32f fill;
    cdtr_color_rgba32f outline;
    float outline_width_px;
    cdtr_color_rgba32f shadow;
    float shadow_offset_x_px;
    float shadow_offset_y_px;
    float shadow_blur_px;
    cdtr_color_rgba32f background;
    float background_padding_x_px;
    float background_padding_y_px;
    float background_radius_px;
    float line_spacing_multiplier;
    /* ABI-1 append-only extension introduced by CutDeck 0.4.7.6.0. */
    float letter_spacing_px;
    uint8_t gradient_enabled;
    uint8_t decoration_line_enabled;
    uint8_t decoration_line_position; /* 0 top, 1 bottom, 2 left, 3 right */
    uint8_t reserved_visual_flags;
    cdtr_color_rgba32f gradient_fill;
    float gradient_angle_degrees;
    cdtr_color_rgba32f secondary_outline;
    float secondary_outline_width_px;
    cdtr_color_rgba32f extrusion;
    float extrusion_depth_px;
    float extrusion_angle_degrees;
    cdtr_color_rgba32f glow;
    float glow_radius_px;
    cdtr_color_rgba32f decoration_line;
    float decoration_line_width_px;
    float decoration_line_length_percent;
    float decoration_line_offset_px;
} cdtr_text_style;

typedef struct cdtr_layout_request {
    uint32_t struct_size;
    const char* text_utf8;
    const cdtr_text_style* style;
    float maximum_width_px;
    float maximum_height_px;
    float dpi_scale;
} cdtr_layout_request;

typedef struct cdtr_text_metrics {
    uint32_t struct_size;
    float layout_width_px;
    float layout_height_px;
    float ink_left_px;
    float ink_top_px;
    float ink_width_px;
    float ink_height_px;
    float first_baseline_px;
    uint32_t line_count;
} cdtr_text_metrics;

typedef struct cdtr_surface_bgra8 {
    uint32_t struct_size;
    uint8_t* pixels;
    uint32_t width_px;
    uint32_t height_px;
    uint32_t stride_bytes;
    uint64_t buffer_size_bytes;
} cdtr_surface_bgra8;

CDTR_API uint32_t CDTR_CALL cdtr_get_abi_version(void);
CDTR_API const char* CDTR_CALL cdtr_get_build_id(void);
CDTR_API cdtr_result CDTR_CALL cdtr_get_capabilities(cdtr_capabilities* output);
CDTR_API cdtr_result CDTR_CALL cdtr_create_context(
    const cdtr_context_options* options,
    cdtr_context** output
);
CDTR_API void CDTR_CALL cdtr_destroy_context(cdtr_context* context);
CDTR_API cdtr_backend CDTR_CALL cdtr_context_get_backend(
    const cdtr_context* context
);
CDTR_API cdtr_result CDTR_CALL cdtr_measure_utf8(
    cdtr_context* context,
    const cdtr_layout_request* request,
    cdtr_text_metrics* output
);
CDTR_API cdtr_result CDTR_CALL cdtr_render_bgra8(
    cdtr_context* context,
    const cdtr_layout_request* request,
    cdtr_surface_bgra8* output
);

#ifdef __cplusplus
}
#endif

#endif
