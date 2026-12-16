#include "cutdeck_text_renderer.h"

#include <windows.h>
#include <psapi.h>

#include <algorithm>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

namespace {

constexpr uint32_t kWidth = 640;
constexpr uint32_t kHeight = 240;
constexpr uint32_t kStride = kWidth * 4;
constexpr size_t kLeakToleranceBytes = 16u * 1024u * 1024u;
constexpr size_t kSteadyStateToleranceBytes = 4u * 1024u * 1024u;

struct ContextOwner {
    cdtr_context* value = nullptr;
    ~ContextOwner() { cdtr_destroy_context(value); }
    ContextOwner(const ContextOwner&) = delete;
    ContextOwner& operator=(const ContextOwner&) = delete;
    ContextOwner() = default;
};

uint64_t fnv1a64(const std::vector<uint8_t>& bytes) {
    uint64_t value = 1469598103934665603ull;
    for (uint8_t byte : bytes) {
        value ^= byte;
        value *= 1099511628211ull;
    }
    return value;
}

size_t private_bytes() {
    PROCESS_MEMORY_COUNTERS_EX counters{};
    counters.cb = static_cast<DWORD>(sizeof(counters));
    if (!GetProcessMemoryInfo(
            GetCurrentProcess(),
            reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&counters),
            static_cast<DWORD>(sizeof(counters)))) {
        return 0;
    }
    return static_cast<size_t>(counters.PrivateUsage);
}

DWORD process_handle_count() {
    DWORD count = 0;
    return GetProcessHandleCount(GetCurrentProcess(), &count) ? count : 0;
}

bool save_pam(
    const std::filesystem::path& path,
    const std::vector<uint8_t>& bgra
) {
    std::ofstream stream(path, std::ios::binary);
    if (!stream) {
        return false;
    }
    stream << "P7\nWIDTH " << kWidth << "\nHEIGHT " << kHeight
           << "\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n";
    for (size_t index = 0; index < bgra.size(); index += 4) {
        const char rgba[4] = {
            static_cast<char>(bgra[index + 2]),
            static_cast<char>(bgra[index + 1]),
            static_cast<char>(bgra[index]),
            static_cast<char>(bgra[index + 3]),
        };
        stream.write(rgba, static_cast<std::streamsize>(sizeof(rgba)));
    }
    return stream.good();
}

cdtr_text_style reference_style() {
    cdtr_text_style style{};
    style.struct_size = sizeof(style);
    style.font_family_utf8 = "Segoe UI";
    style.font_size_px = 56.0f;
    style.font_weight = 600;
    style.alignment = CDTR_ALIGN_CENTER;
    style.opacity = 0.82f;
    style.fill = {0.22f, 0.72f, 1.0f, 0.9f};
    style.outline = {0.02f, 0.03f, 0.06f, 0.9f};
    style.outline_width_px = 3.0f;
    style.shadow = {0.0f, 0.0f, 0.0f, 0.45f};
    style.shadow_offset_x_px = 7.0f;
    style.shadow_offset_y_px = 9.0f;
    style.shadow_blur_px = 8.0f;
    style.background = {0.08f, 0.12f, 0.2f, 0.65f};
    style.background_padding_x_px = 16.0f;
    style.background_padding_y_px = 8.0f;
    style.background_radius_px = 12.0f;
    style.line_spacing_multiplier = 1.15f;
    style.letter_spacing_px = 2.0f;
    style.gradient_enabled = 1;
    style.gradient_fill = {0.95f, 0.35f, 0.72f, 0.9f};
    style.gradient_angle_degrees = 25.0f;
    style.secondary_outline = {0.1f, 0.2f, 0.5f, 0.7f};
    style.secondary_outline_width_px = 5.0f;
    style.extrusion = {0.02f, 0.03f, 0.08f, 0.55f};
    style.extrusion_depth_px = 4.0f;
    style.extrusion_angle_degrees = 45.0f;
    style.glow = {0.2f, 0.65f, 1.0f, 0.45f};
    style.glow_radius_px = 5.0f;
    style.decoration_line_enabled = 1;
    style.decoration_line_position = 1;
    style.decoration_line = {0.95f, 0.8f, 0.3f, 0.9f};
    style.decoration_line_width_px = 3.0f;
    style.decoration_line_length_percent = 42.0f;
    style.decoration_line_offset_px = 5.0f;
    return style;
}

cdtr_layout_request reference_request(const cdtr_text_style* style) {
    cdtr_layout_request request{};
    request.struct_size = sizeof(request);
    request.text_utf8 = "Élégance française\nCutDeck 2026";
    request.style = style;
    request.maximum_width_px = 600.0f;
    request.maximum_height_px = 220.0f;
    request.dpi_scale = 1.0f;
    return request;
}

bool valid_premultiplied_surface(const std::vector<uint8_t>& pixels) {
    bool has_ink = false;
    bool has_transparency = false;
    for (size_t index = 0; index < pixels.size(); index += 4) {
        const uint8_t blue = pixels[index];
        const uint8_t green = pixels[index + 1];
        const uint8_t red = pixels[index + 2];
        const uint8_t alpha = pixels[index + 3];
        has_ink = has_ink || alpha != 0;
        has_transparency = has_transparency || alpha == 0;
        if (blue > alpha || green > alpha || red > alpha) {
            return false;
        }
    }
    return has_ink && has_transparency;
}

bool render_once(
    cdtr_context* context,
    const cdtr_layout_request& request,
    std::vector<uint8_t>& pixels
) {
    std::fill(pixels.begin(), pixels.end(), 0xCD);
    cdtr_surface_bgra8 surface{};
    surface.struct_size = sizeof(surface);
    surface.pixels = pixels.data();
    surface.width_px = kWidth;
    surface.height_px = kHeight;
    surface.stride_bytes = kStride;
    surface.buffer_size_bytes = pixels.size();
    return cdtr_render_bgra8(context, &request, &surface) == CDTR_OK;
}

bool validate_backend(
    uint32_t flags,
    cdtr_backend expected_backend,
    const std::filesystem::path& reference_path,
    std::vector<uint8_t>& reference_pixels,
    cdtr_text_metrics& reference_metrics
) {
    cdtr_context_options options{};
    options.struct_size = sizeof(options);
    options.requested_abi_version = CDTR_ABI_VERSION;
    options.flags = flags;
    ContextOwner context;
    if (cdtr_create_context(&options, &context.value) != CDTR_OK ||
        cdtr_context_get_backend(context.value) != expected_backend) {
        return false;
    }

    const cdtr_text_style style = reference_style();
    const cdtr_layout_request request = reference_request(&style);
    reference_metrics = {};
    reference_metrics.struct_size = sizeof(reference_metrics);
    if (cdtr_measure_utf8(context.value, &request, &reference_metrics) != CDTR_OK ||
        reference_metrics.line_count != 2 ||
        reference_metrics.layout_width_px <= 0.0f ||
        reference_metrics.layout_height_px <= 0.0f) {
        return false;
    }

    reference_pixels.assign(static_cast<size_t>(kStride) * kHeight, 0);
    if (!render_once(context.value, request, reference_pixels) ||
        cdtr_context_get_backend(context.value) != expected_backend ||
        !valid_premultiplied_surface(reference_pixels)) {
        return false;
    }

    std::vector<uint8_t> repeat(reference_pixels.size());
    for (int iteration = 0; iteration < 32; ++iteration) {
        cdtr_text_metrics metrics{};
        metrics.struct_size = sizeof(metrics);
        if (cdtr_measure_utf8(context.value, &request, &metrics) != CDTR_OK ||
            std::memcmp(&metrics, &reference_metrics, sizeof(metrics)) != 0 ||
            !render_once(context.value, request, repeat) ||
            repeat != reference_pixels) {
            return false;
        }
    }

    for (int warmup = 0; warmup < 128; ++warmup) {
        if (!render_once(context.value, request, repeat)) {
            return false;
        }
    }
    const size_t memory_before = private_bytes();
    const DWORD handles_before = process_handle_count();
    for (int iteration = 0; iteration < 1024; ++iteration) {
        if (!render_once(context.value, request, repeat)) {
            return false;
        }
    }
    const size_t memory_middle = private_bytes();
    for (int iteration = 0; iteration < 1024; ++iteration) {
        if (!render_once(context.value, request, repeat)) {
            return false;
        }
    }
    const size_t memory_after = private_bytes();
    const DWORD handles_after = process_handle_count();
    if (memory_before == 0 || memory_middle == 0 || memory_after == 0 ||
        handles_before == 0 || handles_after == 0 ||
        memory_middle > memory_before + kLeakToleranceBytes ||
        memory_after > memory_middle + kSteadyStateToleranceBytes ||
        handles_after > handles_before + 4) {
        std::cerr << "Memory growth: " << memory_before << " -> "
                  << memory_middle << " -> " << memory_after
                  << "; handles: " << handles_before << " -> "
                  << handles_after << '\n';
        return false;
    }

    if (!save_pam(reference_path, reference_pixels)) {
        return false;
    }
    std::cout << reference_path.filename().string() << " fnv1a64="
              << std::hex << fnv1a64(reference_pixels) << std::dec << '\n';
    return true;
}

bool validate_context_lifetime() {
    for (int warmup = 0; warmup < 8; ++warmup) {
        cdtr_context_options options{};
        options.struct_size = sizeof(options);
        options.requested_abi_version = CDTR_ABI_VERSION;
        options.flags = (warmup % 2 == 0)
            ? CDTR_CONTEXT_FORCE_CPU
            : CDTR_CONTEXT_PREFER_WARP;
        ContextOwner context;
        if (cdtr_create_context(&options, &context.value) != CDTR_OK) {
            return false;
        }
    }
    const size_t memory_before = private_bytes();
    const DWORD handles_before = process_handle_count();
    for (int iteration = 0; iteration < 128; ++iteration) {
        cdtr_context_options options{};
        options.struct_size = sizeof(options);
        options.requested_abi_version = CDTR_ABI_VERSION;
        options.flags = (iteration % 2 == 0)
            ? CDTR_CONTEXT_FORCE_CPU
            : CDTR_CONTEXT_PREFER_WARP;
        ContextOwner context;
        if (cdtr_create_context(&options, &context.value) != CDTR_OK) {
            return false;
        }
    }
    const size_t memory_after = private_bytes();
    const DWORD handles_after = process_handle_count();
    return memory_before != 0 && memory_after != 0 &&
        handles_before != 0 && handles_after != 0 &&
        memory_after <= memory_before + kLeakToleranceBytes &&
        handles_after <= handles_before + 4;
}

bool validate_input_guards() {
    cdtr_context_options options{};
    options.struct_size = sizeof(options);
    options.requested_abi_version = CDTR_ABI_VERSION;
    options.flags = CDTR_CONTEXT_FORCE_CPU;
    ContextOwner context;
    if (cdtr_create_context(&options, &context.value) != CDTR_OK) {
        return false;
    }

    const cdtr_text_style style = reference_style();
    cdtr_layout_request request = reference_request(&style);
    request.text_utf8 = "\xF0\x28\x8C\x28";
    cdtr_text_metrics metrics{};
    metrics.struct_size = sizeof(metrics);
    if (cdtr_measure_utf8(context.value, &request, &metrics) !=
        CDTR_ERROR_INVALID_ARGUMENT) {
        return false;
    }

    request = reference_request(&style);
    std::vector<uint8_t> guarded(static_cast<size_t>(kStride) * kHeight, 0xA5);
    cdtr_surface_bgra8 surface{};
    surface.struct_size = sizeof(surface);
    surface.pixels = guarded.data();
    surface.width_px = kWidth;
    surface.height_px = kHeight;
    surface.stride_bytes = kStride;
    surface.buffer_size_bytes = guarded.size() - 1;
    if (cdtr_render_bgra8(context.value, &request, &surface) !=
            CDTR_ERROR_INVALID_ARGUMENT ||
        !std::all_of(guarded.begin(), guarded.end(), [](uint8_t value) {
            return value == 0xA5;
        })) {
        return false;
    }
    return true;
}

bool validate_bundled_fonts(const char* font_directory_utf8) {
    if (font_directory_utf8 == nullptr || *font_directory_utf8 == '\0') {
        return false;
    }
    cdtr_context_options options{};
    options.struct_size = sizeof(options);
    options.requested_abi_version = CDTR_ABI_VERSION;
    options.flags = CDTR_CONTEXT_FORCE_CPU |
        CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS;
    options.font_directory_utf8 = font_directory_utf8;
    ContextOwner context;
    if (cdtr_create_context(&options, &context.value) != CDTR_OK) {
        return false;
    }
    constexpr const char* families[] = {
        "Inter", "Manrope", "Oswald", "Playfair Display", "Lora",
        "Space Grotesk", "Archivo Black", "JetBrains Mono",
    };
    for (const char* family : families) {
        cdtr_text_style style = reference_style();
        style.font_family_utf8 = family;
        const cdtr_layout_request request = reference_request(&style);
        cdtr_text_metrics metrics{};
        metrics.struct_size = sizeof(metrics);
        if (cdtr_measure_utf8(context.value, &request, &metrics) != CDTR_OK ||
            metrics.layout_width_px <= 0.0f || metrics.layout_height_px <= 0.0f) {
            return false;
        }
    }
    return true;
}

}  // namespace

int main(int argc, char** argv) {
    if (cdtr_get_abi_version() != CDTR_ABI_VERSION) {
        return 1;
    }
    cdtr_capabilities capabilities{};
    capabilities.struct_size = sizeof(capabilities);
    const uint32_t required = CDTR_CAP_DIRECTWRITE | CDTR_CAP_WARP |
        CDTR_CAP_WIC_CPU | CDTR_CAP_VISUALS_V3 | CDTR_CAP_BUNDLED_FONTS;
    if (cdtr_get_capabilities(&capabilities) != CDTR_OK ||
        (capabilities.flags & required) != required) {
        return 2;
    }

    const std::filesystem::path output_directory = argc > 1
        ? std::filesystem::path(argv[1])
        : std::filesystem::current_path();
    std::filesystem::create_directories(output_directory);

    std::vector<uint8_t> cpu_pixels;
    std::vector<uint8_t> warp_pixels;
    cdtr_text_metrics cpu_metrics{};
    cdtr_text_metrics warp_metrics{};
    if (!validate_backend(
            CDTR_CONTEXT_FORCE_CPU,
            CDTR_BACKEND_WIC_CPU,
            output_directory / "reference-cpu.pam",
            cpu_pixels,
            cpu_metrics)) {
        return 3;
    }
    if (!validate_backend(
            CDTR_CONTEXT_PREFER_WARP,
            CDTR_BACKEND_D3D11_WARP,
            output_directory / "reference-warp.pam",
            warp_pixels,
            warp_metrics)) {
        return 4;
    }
    if (std::memcmp(&cpu_metrics, &warp_metrics, sizeof(cpu_metrics)) != 0) {
        return 5;
    }
    if (!validate_context_lifetime()) {
        return 6;
    }
    if (!validate_input_guards()) {
        return 7;
    }
    if (argc < 3 || !validate_bundled_fonts(argv[2])) {
        return 8;
    }

    std::ofstream manifest(output_directory / "reference-manifest.json");
    if (!manifest) {
        return 9;
    }
    manifest << "{\n"
             << "  \"build_id\": \"" << cdtr_get_build_id() << "\",\n"
             << "  \"cpu_fnv1a64\": \"" << std::hex
             << fnv1a64(cpu_pixels) << "\",\n"
             << "  \"warp_fnv1a64\": \"" << fnv1a64(warp_pixels)
             << "\"\n}\n" << std::dec;
    if (!manifest.good()) {
        return 10;
    }

    std::cout << "CPU/WARP metrics identical; deterministic references and "
                 "lifetime checks passed.\n";
    return 0;
}
