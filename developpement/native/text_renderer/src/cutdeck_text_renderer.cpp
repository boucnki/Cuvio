#include "cutdeck_text_renderer.h"

#include <algorithm>
#include <cstddef>
#include <cwctype>
#include <cmath>
#include <cstring>
#include <filesystem>
#include <iterator>
#include <mutex>
#include <new>
#include <string>
#include <vector>

namespace {
constexpr char kBuildId[] = "cutdeck-text-renderer-0.4.7.6.1-abi1-zig-x64";
}

#if defined(_WIN32)

#include <d2d1_1.h>
#include <d2d1_1helper.h>
#include <d3d11_1.h>
#include <dwrite.h>
#include <dwrite_1.h>
#include <dwrite_3.h>
#include <dxgi1_2.h>
#include <wincodec.h>
#include <windows.h>
#include <wrl/client.h>

using Microsoft::WRL::ComPtr;

struct cdtr_context {
    uint32_t abi_version = CDTR_ABI_VERSION;
    cdtr_backend backend = CDTR_BACKEND_WIC_CPU;
    DWORD owner_thread = 0;
    bool owns_com_initialization = false;
    ComPtr<IDWriteFactory> dwrite_factory;
    ComPtr<IDWriteFontCollection1> bundled_font_collection;
    ComPtr<ID2D1Factory1> d2d_factory;
    ComPtr<IWICImagingFactory> wic_factory;
    ComPtr<ID3D11Device> d3d_device;
    ComPtr<ID3D11DeviceContext> d3d_immediate;
    ComPtr<ID2D1Device> d2d_device;
    ComPtr<ID2D1DeviceContext> d2d_context;

    ~cdtr_context() {
        d2d_context.Reset();
        d2d_device.Reset();
        d3d_immediate.Reset();
        d3d_device.Reset();
        wic_factory.Reset();
        bundled_font_collection.Reset();
        d2d_factory.Reset();
        dwrite_factory.Reset();
        if (owns_com_initialization && owner_thread == GetCurrentThreadId()) {
            CoUninitialize();
        }
    }
};

namespace {

constexpr float kDefaultMaximumLayoutPx = 16384.0f;
constexpr float kMaximumRasterScale = 4.0f;
constexpr size_t kLegacyTextStyleSize =
    offsetof(cdtr_text_style, line_spacing_multiplier) + sizeof(float);
constexpr size_t kLegacyContextOptionsSize =
    offsetof(cdtr_context_options, reserved) + sizeof(uint32_t);

#define CDTR_HAS_STYLE_FIELD(style, field) \
    ((style).struct_size >= offsetof(cdtr_text_style, field) + sizeof((style).field))

float style_float(
    const cdtr_text_style& style,
    size_t offset,
    float fallback
) {
    if (style.struct_size < offset + sizeof(float)) {
        return fallback;
    }
    float value = fallback;
    std::memcpy(
        &value,
        reinterpret_cast<const uint8_t*>(&style) + offset,
        sizeof(value)
    );
    return std::isfinite(value) ? value : fallback;
}

cdtr_color_rgba32f transparent_color() {
    return {0.0f, 0.0f, 0.0f, 0.0f};
}

cdtr_color_rgba32f visual_color(
    const cdtr_text_style& style,
    size_t offset
) {
    if (style.struct_size < offset + sizeof(cdtr_color_rgba32f)) {
        return transparent_color();
    }
    cdtr_color_rgba32f value{};
    std::memcpy(
        &value,
        reinterpret_cast<const uint8_t*>(&style) + offset,
        sizeof(value)
    );
    return value;
}

bool is_context_thread(const cdtr_context* context) {
    return context != nullptr && context->owner_thread == GetCurrentThreadId();
}

float finite_or(float value, float fallback) {
    return std::isfinite(value) ? value : fallback;
}

float clamp01(float value) {
    return std::clamp(finite_or(value, 0.0f), 0.0f, 1.0f);
}

D2D1_COLOR_F d2d_color(const cdtr_color_rgba32f& color, float opacity) {
    return D2D1::ColorF(
        clamp01(color.red),
        clamp01(color.green),
        clamp01(color.blue),
        clamp01(color.alpha) * clamp01(opacity)
    );
}

struct EffectMargins {
    float left;
    float top;
    float right;
    float bottom;
};

EffectMargins effect_margins(
    const cdtr_text_style& style,
    IDWriteTextLayout* layout
) {
    const float outline = style.outline.alpha > 0.0f
        ? std::clamp(
            finite_or(style.outline_width_px, 0.0f),
            0.0f,
            64.0f * kMaximumRasterScale
        )
        : 0.0f;
    const float padding_x = style.background.alpha > 0.0f
        ? std::clamp(finite_or(style.background_padding_x_px, 0.0f), 0.0f, 2000.0f)
        : 0.0f;
    const float padding_y = style.background.alpha > 0.0f
        ? std::clamp(finite_or(style.background_padding_y_px, 0.0f), 0.0f, 2000.0f)
        : 0.0f;
    const float blur = style.shadow.alpha > 0.0f
        ? std::clamp(finite_or(style.shadow_blur_px, 0.0f), 0.0f, 512.0f)
        : 0.0f;
    const float shadow_x = style.shadow.alpha > 0.0f
        ? std::clamp(finite_or(style.shadow_offset_x_px, 0.0f), -2000.0f, 2000.0f)
        : 0.0f;
    const float shadow_y = style.shadow.alpha > 0.0f
        ? std::clamp(finite_or(style.shadow_offset_y_px, 0.0f), -2000.0f, 2000.0f)
        : 0.0f;
    const cdtr_color_rgba32f secondary = visual_color(
        style,
        offsetof(cdtr_text_style, secondary_outline)
    );
    const float secondary_outline = secondary.alpha > 0.0f
        ? std::clamp(style_float(
            style,
            offsetof(cdtr_text_style, secondary_outline_width_px),
            0.0f
        ), 0.0f, 128.0f * kMaximumRasterScale)
        : 0.0f;
    const cdtr_color_rgba32f glow_color = visual_color(
        style,
        offsetof(cdtr_text_style, glow)
    );
    const float glow = glow_color.alpha > 0.0f
        ? std::clamp(style_float(
            style,
            offsetof(cdtr_text_style, glow_radius_px),
            0.0f
        ), 0.0f, 256.0f * kMaximumRasterScale)
        : 0.0f;
    const cdtr_color_rgba32f extrusion_color = visual_color(
        style,
        offsetof(cdtr_text_style, extrusion)
    );
    const float extrusion = extrusion_color.alpha > 0.0f
        ? std::clamp(style_float(
            style,
            offsetof(cdtr_text_style, extrusion_depth_px),
            0.0f
        ), 0.0f, 256.0f * kMaximumRasterScale)
        : 0.0f;
    const bool decoration = CDTR_HAS_STYLE_FIELD(style, decoration_line_enabled) &&
        style.decoration_line_enabled != 0;
    const float decoration_extent = decoration
        ? std::abs(style_float(
            style,
            offsetof(cdtr_text_style, decoration_line_offset_px),
            0.0f
        )) + std::max(1.0f, style_float(
            style,
            offsetof(cdtr_text_style, decoration_line_width_px),
            1.0f
        ))
        : 0.0f;
    float glyph_horizontal = 0.0f;
    float glyph_vertical = 0.0f;
    if (layout != nullptr) {
        DWRITE_TEXT_METRICS metrics{};
        DWRITE_OVERHANG_METRICS overhang{};
        if (SUCCEEDED(layout->GetMetrics(&metrics)) &&
            SUCCEEDED(layout->GetOverhangMetrics(&overhang))) {
            const float ink_left = metrics.left - overhang.left;
            const float ink_width = std::max(
                0.0f, metrics.width + overhang.left + overhang.right
            );
            glyph_horizontal = std::max({
                0.0f,
                -ink_left,
                ink_left + ink_width - layout->GetMaxWidth()
            });
            glyph_vertical = std::max(0.0f, -(metrics.top - overhang.top));
        }
    }
    const float horizontal = std::ceil(std::max({
        outline, secondary_outline, glow, extrusion, decoration_extent,
        padding_x, std::abs(shadow_x) + blur, glyph_horizontal
    })) + 2.0f;
    const float vertical = std::ceil(std::max({
        outline, secondary_outline, glow, extrusion, decoration_extent,
        padding_y, std::abs(shadow_y) + blur, glyph_vertical
    })) + 2.0f;
    return {horizontal, vertical, horizontal, vertical};
}

cdtr_result result_from_hresult(HRESULT result) {
    if (result == E_INVALIDARG || result == E_POINTER) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    if (result == E_OUTOFMEMORY) {
        return CDTR_ERROR_OUT_OF_MEMORY;
    }
    return CDTR_ERROR_INTERNAL;
}

cdtr_result utf8_to_utf16(const char* source, std::wstring& output) {
    if (source == nullptr) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    if (*source == '\0') {
        output.clear();
        return CDTR_OK;
    }
    const int count = MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, source, -1, nullptr, 0
    );
    if (count <= 0) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    std::vector<wchar_t> buffer(static_cast<size_t>(count));
    if (MultiByteToWideChar(
            CP_UTF8,
            MB_ERR_INVALID_CHARS,
            source,
            -1,
            buffer.data(),
            count
        ) != count) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    output.assign(buffer.data(), static_cast<size_t>(count - 1));
    return CDTR_OK;
}

cdtr_result initialize_bundled_font_collection(
    cdtr_context* context,
    const char* directory_utf8
) {
    if (directory_utf8 == nullptr || *directory_utf8 == '\0') {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    std::wstring directory;
    const cdtr_result converted = utf8_to_utf16(directory_utf8, directory);
    if (converted != CDTR_OK || directory.empty()) {
        return converted != CDTR_OK ? converted : CDTR_ERROR_INVALID_ARGUMENT;
    }
    // Texture renders create short-lived, thread-affine contexts. Building a
    // DirectWrite collection requires parsing every packaged font file, so do
    // it only once per process and share the immutable collection afterwards.
    static std::mutex collection_mutex;
    static std::wstring cached_directory;
    static ComPtr<IDWriteFontCollection1> cached_collection;
    std::lock_guard<std::mutex> lock(collection_mutex);
    if (cached_collection != nullptr && cached_directory == directory) {
        context->bundled_font_collection = cached_collection;
        return CDTR_OK;
    }
    ComPtr<IDWriteFactory5> factory5;
    if (FAILED(context->dwrite_factory.As(&factory5))) {
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }
    ComPtr<IDWriteFontSetBuilder1> builder;
    HRESULT result = factory5->CreateFontSetBuilder(builder.GetAddressOf());
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    size_t added = 0;
    try {
        for (const auto& entry : std::filesystem::directory_iterator(directory)) {
            if (!entry.is_regular_file()) {
                continue;
            }
            std::wstring extension = entry.path().extension().wstring();
            std::transform(
                extension.begin(), extension.end(), extension.begin(),
                [](wchar_t value) { return static_cast<wchar_t>(std::towlower(value)); }
            );
            if (extension != L".ttf" && extension != L".otf") {
                continue;
            }
            ComPtr<IDWriteFontFile> file;
            result = context->dwrite_factory->CreateFontFileReference(
                entry.path().c_str(), nullptr, file.GetAddressOf()
            );
            if (FAILED(result) || FAILED(builder->AddFontFile(file.Get()))) {
                return CDTR_ERROR_RENDERER_UNAVAILABLE;
            }
            ++added;
        }
    } catch (const std::filesystem::filesystem_error&) {
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }
    if (added == 0) {
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }
    ComPtr<IDWriteFontSet> font_set;
    result = builder->CreateFontSet(font_set.GetAddressOf());
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    result = factory5->CreateFontCollectionFromFontSet(
        font_set.Get(), context->bundled_font_collection.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    cached_directory = directory;
    cached_collection = context->bundled_font_collection;
    return CDTR_OK;
}

cdtr_result validate_layout_request(const cdtr_layout_request* request) {
    if (request == nullptr ||
        request->struct_size < sizeof(cdtr_layout_request) ||
        request->style == nullptr ||
        request->style->struct_size < kLegacyTextStyleSize ||
        request->text_utf8 == nullptr) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    const cdtr_text_style& style = *request->style;
    if (!std::isfinite(style.font_size_px) || style.font_size_px <= 0.0f ||
        !std::isfinite(request->maximum_width_px) ||
        !std::isfinite(request->maximum_height_px) ||
        !std::isfinite(request->dpi_scale) || request->dpi_scale <= 0.0f) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    return CDTR_OK;
}

cdtr_result create_text_layout(
    cdtr_context* context,
    const cdtr_layout_request* request,
    ComPtr<IDWriteTextLayout>& layout
) {
    const cdtr_result validation = validate_layout_request(request);
    if (validation != CDTR_OK) {
        return validation;
    }

    std::wstring text;
    std::wstring font_family;
    cdtr_result converted = utf8_to_utf16(request->text_utf8, text);
    if (converted != CDTR_OK) {
        return converted;
    }
    converted = utf8_to_utf16(
        request->style->font_family_utf8 != nullptr
            ? request->style->font_family_utf8
            : "Segoe UI",
        font_family
    );
    if (converted != CDTR_OK || font_family.empty()) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    if (text.size() > static_cast<size_t>(UINT32_MAX)) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }

    const cdtr_text_style& style = *request->style;
    const auto weight = static_cast<DWRITE_FONT_WEIGHT>(
        std::clamp<unsigned int>(style.font_weight, 1u, 999u)
    );
    const auto font_style = style.italic != 0
        ? DWRITE_FONT_STYLE_ITALIC
        : DWRITE_FONT_STYLE_NORMAL;

    ComPtr<IDWriteTextFormat> format;
    HRESULT result = context->dwrite_factory->CreateTextFormat(
        font_family.c_str(),
        context->bundled_font_collection.Get(),
        weight,
        font_style,
        DWRITE_FONT_STRETCH_NORMAL,
        style.font_size_px,
        L"fr-FR",
        format.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    DWRITE_TEXT_ALIGNMENT alignment = DWRITE_TEXT_ALIGNMENT_LEADING;
    if (style.alignment == CDTR_ALIGN_CENTER) {
        alignment = DWRITE_TEXT_ALIGNMENT_CENTER;
    } else if (style.alignment == CDTR_ALIGN_TRAILING) {
        alignment = DWRITE_TEXT_ALIGNMENT_TRAILING;
    } else if (style.alignment != CDTR_ALIGN_LEADING) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    if (FAILED(format->SetTextAlignment(alignment)) ||
        FAILED(format->SetParagraphAlignment(DWRITE_PARAGRAPH_ALIGNMENT_NEAR)) ||
        FAILED(format->SetWordWrapping(DWRITE_WORD_WRAPPING_WRAP))) {
        return CDTR_ERROR_INTERNAL;
    }

    const float line_spacing = finite_or(style.line_spacing_multiplier, 1.0f);
    if (line_spacing > 0.0f && std::abs(line_spacing - 1.0f) > 0.0001f) {
        const float line_height = style.font_size_px * line_spacing;
        const float baseline = std::min(line_height, style.font_size_px * 0.82f);
        result = format->SetLineSpacing(
            DWRITE_LINE_SPACING_METHOD_UNIFORM, line_height, baseline
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
    }

    const float maximum_width = request->maximum_width_px > 0.0f
        ? request->maximum_width_px
        : kDefaultMaximumLayoutPx;
    const float maximum_height = request->maximum_height_px > 0.0f
        ? request->maximum_height_px
        : kDefaultMaximumLayoutPx;
    result = context->dwrite_factory->CreateTextLayout(
        text.data(),
        static_cast<UINT32>(text.size()),
        format.Get(),
        maximum_width,
        maximum_height,
        layout.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    const float letter_spacing = style_float(
        style,
        offsetof(cdtr_text_style, letter_spacing_px),
        0.0f
    );
    if (std::abs(letter_spacing) > 0.0001f && !text.empty()) {
        ComPtr<IDWriteTextLayout1> layout1;
        if (SUCCEEDED(layout.As(&layout1))) {
            const DWRITE_TEXT_RANGE range{
                0u, static_cast<UINT32>(text.size())
            };
            result = layout1->SetCharacterSpacing(
                0.0f,
                std::clamp(letter_spacing, -50.0f, 200.0f),
                0.0f,
                range
            );
            if (FAILED(result)) {
                return result_from_hresult(result);
            }
        }
    }
    return CDTR_OK;
}

cdtr_result draw_text_layout(
    ID2D1RenderTarget* target,
    IDWriteTextLayout* layout,
    const cdtr_text_style& style
) {
    target->SetTransform(D2D1::Matrix3x2F::Identity());
    target->SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
    DWRITE_TEXT_METRICS metrics{};
    HRESULT result = layout->GetMetrics(&metrics);
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    const EffectMargins margins = effect_margins(style, layout);
    const D2D1_POINT_2F origin = D2D1::Point2F(margins.left, margins.top);

    const float content_width = std::max(
        1.0f, metrics.widthIncludingTrailingWhitespace
    );
    float content_x = origin.x;
    const float layout_width = layout->GetMaxWidth();
    if (style.alignment == CDTR_ALIGN_CENTER) {
        content_x += std::max(0.0f, (layout_width - content_width) * 0.5f);
    } else if (style.alignment == CDTR_ALIGN_TRAILING) {
        content_x += std::max(0.0f, layout_width - content_width);
    }

    ComPtr<ID2D1Brush> fill_brush;
    const bool gradient_enabled =
        CDTR_HAS_STYLE_FIELD(style, gradient_enabled) &&
        style.gradient_enabled != 0;
    if (gradient_enabled) {
        const cdtr_color_rgba32f gradient_color = visual_color(
            style,
            offsetof(cdtr_text_style, gradient_fill)
        );
        const float angle_degrees = style_float(
            style,
            offsetof(cdtr_text_style, gradient_angle_degrees),
            0.0f
        );
        constexpr float pi = 3.14159265358979323846f;
        const float angle = angle_degrees * pi / 180.0f;
        const float radius = std::max(content_width, std::max(1.0f, metrics.height)) * 0.5f;
        const D2D1_POINT_2F center = D2D1::Point2F(
            content_x + content_width * 0.5f,
            origin.y + std::max(1.0f, metrics.height) * 0.5f
        );
        D2D1_GRADIENT_STOP stops[2] = {
            {0.0f, d2d_color(style.fill, style.opacity)},
            {1.0f, d2d_color(gradient_color, style.opacity)},
        };
        ComPtr<ID2D1GradientStopCollection> collection;
        result = target->CreateGradientStopCollection(
            stops, 2, collection.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        ComPtr<ID2D1LinearGradientBrush> gradient_brush;
        result = target->CreateLinearGradientBrush(
            D2D1::LinearGradientBrushProperties(
                D2D1::Point2F(
                    center.x - std::cos(angle) * radius,
                    center.y - std::sin(angle) * radius
                ),
                D2D1::Point2F(
                    center.x + std::cos(angle) * radius,
                    center.y + std::sin(angle) * radius
                )
            ),
            collection.Get(),
            gradient_brush.GetAddressOf()
        );
        if (FAILED(result) || FAILED(gradient_brush.As(&fill_brush))) {
            return CDTR_ERROR_INTERNAL;
        }
    } else {
        ComPtr<ID2D1SolidColorBrush> solid_fill;
        result = target->CreateSolidColorBrush(
            d2d_color(style.fill, style.opacity), solid_fill.GetAddressOf()
        );
        if (FAILED(result) || FAILED(solid_fill.As(&fill_brush))) {
            return CDTR_ERROR_INTERNAL;
        }
    }

    if (style.background.alpha > 0.0f) {
        ComPtr<ID2D1SolidColorBrush> background_brush;
        result = target->CreateSolidColorBrush(
            d2d_color(style.background, style.opacity), background_brush.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        const float padding_x = std::clamp(
            finite_or(style.background_padding_x_px, 0.0f), 0.0f, 2000.0f
        );
        const float padding_y = std::clamp(
            finite_or(style.background_padding_y_px, 0.0f), 0.0f, 2000.0f
        );
        const D2D1_RECT_F rectangle = D2D1::RectF(
            content_x - padding_x,
            origin.y - padding_y,
            content_x + content_width + padding_x,
            origin.y + std::max(1.0f, metrics.height) + padding_y
        );
        const float radius = std::clamp(
            finite_or(style.background_radius_px, 0.0f), 0.0f,
            std::min(rectangle.right - rectangle.left,
                     rectangle.bottom - rectangle.top) * 0.5f
        );
        target->FillRoundedRectangle(
            D2D1::RoundedRect(rectangle, radius, radius), background_brush.Get()
        );
    }

    const cdtr_color_rgba32f extrusion_color = visual_color(
        style,
        offsetof(cdtr_text_style, extrusion)
    );
    const float extrusion_depth = std::clamp(style_float(
        style,
        offsetof(cdtr_text_style, extrusion_depth_px),
        0.0f
    ), 0.0f, 256.0f * kMaximumRasterScale);
    if (extrusion_color.alpha > 0.0f && extrusion_depth > 0.0f) {
        ComPtr<ID2D1SolidColorBrush> brush;
        result = target->CreateSolidColorBrush(
            d2d_color(extrusion_color, style.opacity), brush.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        constexpr float pi = 3.14159265358979323846f;
        const float angle = style_float(
            style,
            offsetof(cdtr_text_style, extrusion_angle_degrees),
            45.0f
        ) * pi / 180.0f;
        const int samples = std::min(64, std::max(1, static_cast<int>(std::ceil(extrusion_depth))));
        for (int index = samples; index >= 1; --index) {
            const float distance = extrusion_depth * static_cast<float>(index) /
                static_cast<float>(samples);
            target->DrawTextLayout(
                D2D1::Point2F(origin.x + std::cos(angle) * distance,
                              origin.y + std::sin(angle) * distance),
                layout, brush.Get(), D2D1_DRAW_TEXT_OPTIONS_CLIP
            );
        }
    }

    const cdtr_color_rgba32f glow_color = visual_color(
        style,
        offsetof(cdtr_text_style, glow)
    );
    const float glow_radius = std::clamp(style_float(
        style,
        offsetof(cdtr_text_style, glow_radius_px),
        0.0f
    ), 0.0f, 256.0f * kMaximumRasterScale);
    if (glow_color.alpha > 0.0f && glow_radius > 0.0f) {
        cdtr_color_rgba32f diluted = glow_color;
        diluted.alpha *= 0.14f;
        ComPtr<ID2D1SolidColorBrush> brush;
        result = target->CreateSolidColorBrush(
            d2d_color(diluted, style.opacity), brush.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        constexpr float pi = 3.14159265358979323846f;
        for (int ring = 1; ring <= 3; ++ring) {
            const float distance = glow_radius * static_cast<float>(ring) / 3.0f;
            for (int index = 0; index < 16; ++index) {
                const float angle = 2.0f * pi * static_cast<float>(index) / 16.0f;
                target->DrawTextLayout(
                    D2D1::Point2F(origin.x + std::cos(angle) * distance,
                                  origin.y + std::sin(angle) * distance),
                    layout, brush.Get(), D2D1_DRAW_TEXT_OPTIONS_CLIP
                );
            }
        }
    }

    if (style.shadow.alpha > 0.0f) {
        const float blur = std::clamp(
            finite_or(style.shadow_blur_px, 0.0f), 0.0f, 512.0f
        );
        cdtr_color_rgba32f shadow_color = style.shadow;
        const bool blurred = blur > 0.1f;
        shadow_color.alpha *= blurred ? 0.22f : 1.0f;
        ComPtr<ID2D1SolidColorBrush> shadow_brush;
        result = target->CreateSolidColorBrush(
            d2d_color(shadow_color, style.opacity), shadow_brush.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        const float offset_x = finite_or(style.shadow_offset_x_px, 0.0f);
        const float offset_y = finite_or(style.shadow_offset_y_px, 0.0f);
        if (!blurred) {
            target->DrawTextLayout(
                D2D1::Point2F(origin.x + offset_x, origin.y + offset_y),
                layout, shadow_brush.Get(), D2D1_DRAW_TEXT_OPTIONS_CLIP
            );
        } else {
            constexpr float directions[9][2] = {
                {-1.0f, -1.0f}, {0.0f, -1.0f}, {1.0f, -1.0f},
                {-1.0f,  0.0f}, {0.0f,  0.0f}, {1.0f,  0.0f},
                {-1.0f,  1.0f}, {0.0f,  1.0f}, {1.0f,  1.0f},
            };
            const float radius = blur * 0.7f;
            for (const auto& direction : directions) {
                target->DrawTextLayout(
                    D2D1::Point2F(origin.x + offset_x + direction[0] * radius,
                                  origin.y + offset_y + direction[1] * radius),
                    layout, shadow_brush.Get(), D2D1_DRAW_TEXT_OPTIONS_CLIP
                );
            }
        }
    }

    auto draw_outline = [&](const cdtr_color_rgba32f& color, float width) -> cdtr_result {
        if (color.alpha <= 0.0f || width <= 0.0f) {
            return CDTR_OK;
        }
        ComPtr<ID2D1SolidColorBrush> brush;
        const HRESULT brush_result = target->CreateSolidColorBrush(
            d2d_color(color, style.opacity), brush.GetAddressOf()
        );
        if (FAILED(brush_result)) {
            return result_from_hresult(brush_result);
        }
        const int samples = width > 8.0f ? 24 : 16;
        constexpr float pi = 3.14159265358979323846f;
        for (int index = 0; index < samples; ++index) {
            const float angle = 2.0f * pi * static_cast<float>(index) /
                static_cast<float>(samples);
            target->DrawTextLayout(
                D2D1::Point2F(origin.x + std::cos(angle) * width,
                              origin.y + std::sin(angle) * width),
                layout, brush.Get(), D2D1_DRAW_TEXT_OPTIONS_CLIP
            );
        }
        return CDTR_OK;
    };

    const cdtr_color_rgba32f secondary_color = visual_color(
        style,
        offsetof(cdtr_text_style, secondary_outline)
    );
    const float secondary_width = std::clamp(style_float(
        style,
        offsetof(cdtr_text_style, secondary_outline_width_px),
        0.0f
    ), 0.0f, 128.0f * kMaximumRasterScale);
    const cdtr_result secondary_result = draw_outline(
        secondary_color, secondary_width
    );
    if (secondary_result != CDTR_OK) {
        return secondary_result;
    }

    const float outline_width = std::clamp(
        finite_or(style.outline_width_px, 0.0f),
        0.0f,
        64.0f * kMaximumRasterScale
    );
    const cdtr_result outline_result = draw_outline(style.outline, outline_width);
    if (outline_result != CDTR_OK) {
        return outline_result;
    }

    if (CDTR_HAS_STYLE_FIELD(style, decoration_line_enabled) &&
        style.decoration_line_enabled != 0) {
        const cdtr_color_rgba32f line_color = visual_color(
            style,
            offsetof(cdtr_text_style, decoration_line)
        );
        ComPtr<ID2D1SolidColorBrush> line_brush;
        result = target->CreateSolidColorBrush(
            d2d_color(line_color, style.opacity), line_brush.GetAddressOf()
        );
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
        const float thickness = std::clamp(style_float(
            style,
            offsetof(cdtr_text_style, decoration_line_width_px),
            4.0f
        ), 1.0f, 128.0f);
        const float length = content_width * std::clamp(style_float(
            style,
            offsetof(cdtr_text_style, decoration_line_length_percent),
            100.0f
        ), 5.0f, 200.0f) / 100.0f;
        const float offset = style_float(
            style,
            offsetof(cdtr_text_style, decoration_line_offset_px),
            12.0f
        );
        const uint8_t position = CDTR_HAS_STYLE_FIELD(style, decoration_line_position)
            ? style.decoration_line_position
            : 1u;
        D2D1_RECT_F line{};
        if (position <= 1u) {
            const float x = content_x + (content_width - length) * 0.5f;
            const float y = position == 0u
                ? origin.y - offset - thickness
                : origin.y + std::max(1.0f, metrics.height) + offset;
            line = D2D1::RectF(x, y, x + length, y + thickness);
        } else {
            const float vertical_length = std::max(1.0f, metrics.height) *
                std::clamp(length / content_width, 0.05f, 2.0f);
            const float x = position == 2u
                ? content_x - offset - thickness
                : content_x + content_width + offset;
            const float y = origin.y + (std::max(1.0f, metrics.height) - vertical_length) * 0.5f;
            line = D2D1::RectF(x, y, x + thickness, y + vertical_length);
        }
        target->FillRoundedRectangle(
            D2D1::RoundedRect(line, thickness * 0.5f, thickness * 0.5f),
            line_brush.Get()
        );
    }
    target->DrawTextLayout(
        origin,
        layout,
        fill_brush.Get(),
        D2D1_DRAW_TEXT_OPTIONS_CLIP
    );
    return CDTR_OK;
}

cdtr_result render_wic_cpu(
    cdtr_context* context,
    IDWriteTextLayout* layout,
    const cdtr_text_style& style,
    cdtr_surface_bgra8* output
) {
    ComPtr<IWICBitmap> bitmap;
    HRESULT result = context->wic_factory->CreateBitmap(
        output->width_px,
        output->height_px,
        GUID_WICPixelFormat32bppPBGRA,
        WICBitmapCacheOnLoad,
        bitmap.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    const D2D1_RENDER_TARGET_PROPERTIES properties = D2D1::RenderTargetProperties(
        D2D1_RENDER_TARGET_TYPE_SOFTWARE,
        D2D1::PixelFormat(
            DXGI_FORMAT_B8G8R8A8_UNORM,
            D2D1_ALPHA_MODE_PREMULTIPLIED
        ),
        96.0f,
        96.0f,
        D2D1_RENDER_TARGET_USAGE_NONE,
        D2D1_FEATURE_LEVEL_DEFAULT
    );
    ComPtr<ID2D1RenderTarget> target;
    result = context->d2d_factory->CreateWicBitmapRenderTarget(
        bitmap.Get(), properties, target.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    target->BeginDraw();
    target->Clear(D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.0f));
    const cdtr_result draw_result = draw_text_layout(
        target.Get(), layout, style
    );
    if (draw_result != CDTR_OK) {
        return draw_result;
    }
    result = target->EndDraw();
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    WICRect rectangle{
        0,
        0,
        static_cast<INT>(output->width_px),
        static_cast<INT>(output->height_px)
    };
    ComPtr<IWICBitmapLock> lock;
    result = bitmap->Lock(&rectangle, WICBitmapLockRead, lock.GetAddressOf());
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    UINT source_stride = 0;
    UINT source_size = 0;
    BYTE* source_pixels = nullptr;
    if (FAILED(lock->GetStride(&source_stride)) ||
        FAILED(lock->GetDataPointer(&source_size, &source_pixels)) ||
        source_pixels == nullptr) {
        return CDTR_ERROR_INTERNAL;
    }
    const size_t row_bytes = static_cast<size_t>(output->width_px) * 4u;
    if (source_stride < row_bytes ||
        source_size < static_cast<size_t>(source_stride) * output->height_px) {
        return CDTR_ERROR_INTERNAL;
    }
    for (uint32_t row = 0; row < output->height_px; ++row) {
        std::memcpy(
            output->pixels + static_cast<size_t>(row) * output->stride_bytes,
            source_pixels + static_cast<size_t>(row) * source_stride,
            row_bytes
        );
    }
    return CDTR_OK;
}

cdtr_result render_d3d11_warp(
    cdtr_context* context,
    IDWriteTextLayout* layout,
    const cdtr_text_style& style,
    cdtr_surface_bgra8* output
) {
    D3D11_TEXTURE2D_DESC description{};
    description.Width = output->width_px;
    description.Height = output->height_px;
    description.MipLevels = 1;
    description.ArraySize = 1;
    description.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    description.SampleDesc.Count = 1;
    description.Usage = D3D11_USAGE_DEFAULT;
    description.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;

    ComPtr<ID3D11Texture2D> texture;
    HRESULT result = context->d3d_device->CreateTexture2D(
        &description, nullptr, texture.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    ComPtr<IDXGISurface> surface;
    result = texture.As(&surface);
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    const D2D1_BITMAP_PROPERTIES1 bitmap_properties = D2D1::BitmapProperties1(
        D2D1_BITMAP_OPTIONS_TARGET,
        D2D1::PixelFormat(
            DXGI_FORMAT_B8G8R8A8_UNORM,
            D2D1_ALPHA_MODE_PREMULTIPLIED
        ),
        96.0f,
        96.0f
    );
    ComPtr<ID2D1Bitmap1> target_bitmap;
    result = context->d2d_context->CreateBitmapFromDxgiSurface(
        surface.Get(), &bitmap_properties, target_bitmap.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    context->d2d_context->SetTarget(target_bitmap.Get());
    context->d2d_context->BeginDraw();
    context->d2d_context->Clear(D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.0f));
    const cdtr_result draw_result = draw_text_layout(
        context->d2d_context.Get(), layout, style
    );
    if (draw_result != CDTR_OK) {
        context->d2d_context->EndDraw();
        context->d2d_context->SetTarget(nullptr);
        return draw_result;
    }
    result = context->d2d_context->EndDraw();
    context->d2d_context->SetTarget(nullptr);
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    D3D11_TEXTURE2D_DESC staging_description = description;
    staging_description.Usage = D3D11_USAGE_STAGING;
    staging_description.BindFlags = 0;
    staging_description.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    ComPtr<ID3D11Texture2D> staging;
    result = context->d3d_device->CreateTexture2D(
        &staging_description, nullptr, staging.GetAddressOf()
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    context->d3d_immediate->CopyResource(staging.Get(), texture.Get());

    D3D11_MAPPED_SUBRESOURCE mapped{};
    result = context->d3d_immediate->Map(
        staging.Get(), 0, D3D11_MAP_READ, 0, &mapped
    );
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    const size_t row_bytes = static_cast<size_t>(output->width_px) * 4u;
    if (mapped.pData == nullptr || mapped.RowPitch < row_bytes) {
        context->d3d_immediate->Unmap(staging.Get(), 0);
        return CDTR_ERROR_INTERNAL;
    }
    const auto* source = static_cast<const uint8_t*>(mapped.pData);
    for (uint32_t row = 0; row < output->height_px; ++row) {
        std::memcpy(
            output->pixels + static_cast<size_t>(row) * output->stride_bytes,
            source + static_cast<size_t>(row) * mapped.RowPitch,
            row_bytes
        );
    }
    context->d3d_immediate->Unmap(staging.Get(), 0);
    return CDTR_OK;
}

cdtr_result initialize_factories(cdtr_context* context) {
    HRESULT result = DWriteCreateFactory(
        DWRITE_FACTORY_TYPE_SHARED,
        __uuidof(IDWriteFactory),
        reinterpret_cast<IUnknown**>(context->dwrite_factory.GetAddressOf())
    );
    if (FAILED(result)) {
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }

    D2D1_FACTORY_OPTIONS options{};
#if defined(_DEBUG)
    options.debugLevel = D2D1_DEBUG_LEVEL_WARNING;
#endif
    result = D2D1CreateFactory(
        D2D1_FACTORY_TYPE_SINGLE_THREADED,
        __uuidof(ID2D1Factory1),
        &options,
        reinterpret_cast<void**>(context->d2d_factory.GetAddressOf())
    );
    if (FAILED(result)) {
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }

    result = CoCreateInstance(
        CLSID_WICImagingFactory2,
        nullptr,
        CLSCTX_INPROC_SERVER,
        IID_PPV_ARGS(context->wic_factory.GetAddressOf())
    );
    if (FAILED(result)) {
        result = CoCreateInstance(
            CLSID_WICImagingFactory,
            nullptr,
            CLSCTX_INPROC_SERVER,
            IID_PPV_ARGS(context->wic_factory.ReleaseAndGetAddressOf())
        );
    }
    return SUCCEEDED(result) ? CDTR_OK : CDTR_ERROR_RENDERER_UNAVAILABLE;
}

bool initialize_warp(cdtr_context* context) {
    constexpr D3D_FEATURE_LEVEL feature_levels[] = {
        D3D_FEATURE_LEVEL_11_1,
        D3D_FEATURE_LEVEL_11_0,
        D3D_FEATURE_LEVEL_10_1,
        D3D_FEATURE_LEVEL_10_0,
    };
    HRESULT created = D3D11CreateDevice(
        nullptr,
        D3D_DRIVER_TYPE_WARP,
        nullptr,
        D3D11_CREATE_DEVICE_BGRA_SUPPORT,
        feature_levels,
        static_cast<UINT>(std::size(feature_levels)),
        D3D11_SDK_VERSION,
        context->d3d_device.GetAddressOf(),
        nullptr,
        context->d3d_immediate.GetAddressOf()
    );
    if (created == E_INVALIDARG) {
        created = D3D11CreateDevice(
            nullptr,
            D3D_DRIVER_TYPE_WARP,
            nullptr,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            feature_levels + 1,
            static_cast<UINT>(std::size(feature_levels) - 1),
            D3D11_SDK_VERSION,
            context->d3d_device.ReleaseAndGetAddressOf(),
            nullptr,
            context->d3d_immediate.ReleaseAndGetAddressOf()
        );
    }
    if (FAILED(created)) {
        return false;
    }
    ComPtr<IDXGIDevice> dxgi_device;
    if (FAILED(context->d3d_device.As(&dxgi_device)) ||
        FAILED(context->d2d_factory->CreateDevice(
            dxgi_device.Get(), context->d2d_device.GetAddressOf()
        )) ||
        FAILED(context->d2d_device->CreateDeviceContext(
            D2D1_DEVICE_CONTEXT_OPTIONS_NONE,
            context->d2d_context.GetAddressOf()
        ))) {
        context->d2d_context.Reset();
        context->d2d_device.Reset();
        context->d3d_immediate.Reset();
        context->d3d_device.Reset();
        return false;
    }
    context->backend = CDTR_BACKEND_D3D11_WARP;
    return true;
}

}  // namespace

uint32_t CDTR_CALL cdtr_get_abi_version(void) {
    return CDTR_ABI_VERSION;
}

const char* CDTR_CALL cdtr_get_build_id(void) {
    return kBuildId;
}

cdtr_result CDTR_CALL cdtr_get_capabilities(cdtr_capabilities* output) {
    if (output == nullptr || output->struct_size < sizeof(cdtr_capabilities)) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    output->abi_version = CDTR_ABI_VERSION;
    output->flags = CDTR_CAP_DIRECTWRITE |
        CDTR_CAP_WARP |
        CDTR_CAP_WIC_CPU |
        CDTR_CAP_VISUALS_V3 |
        CDTR_CAP_BUNDLED_FONTS;
    output->reserved = 0u;
    return CDTR_OK;
}

cdtr_result CDTR_CALL cdtr_create_context(
    const cdtr_context_options* options,
    cdtr_context** output
) {
    if (options == nullptr || output == nullptr ||
        options->struct_size < kLegacyContextOptionsSize) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    *output = nullptr;
    if (options->requested_abi_version != CDTR_ABI_VERSION ||
        ((options->flags & CDTR_CONTEXT_FORCE_CPU) != 0u &&
         (options->flags & CDTR_CONTEXT_PREFER_WARP) != 0u)) {
        return options->requested_abi_version != CDTR_ABI_VERSION
            ? CDTR_ERROR_INCOMPATIBLE_ABI
            : CDTR_ERROR_INVALID_ARGUMENT;
    }

    cdtr_context* context = new (std::nothrow) cdtr_context{};
    if (context == nullptr) {
        return CDTR_ERROR_OUT_OF_MEMORY;
    }
    context->owner_thread = GetCurrentThreadId();
    const HRESULT com_result = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    if (SUCCEEDED(com_result)) {
        context->owns_com_initialization = true;
    } else if (com_result != RPC_E_CHANGED_MODE) {
        delete context;
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }

    const cdtr_result factories = initialize_factories(context);
    if (factories != CDTR_OK) {
        delete context;
        return factories;
    }
    const bool require_custom_fonts =
        (options->flags & CDTR_CONTEXT_REQUIRE_CUSTOM_FONTS) != 0u;
    const char* font_directory = nullptr;
    if (options->struct_size >=
        offsetof(cdtr_context_options, font_directory_utf8) + sizeof(const char*)) {
        std::memcpy(
            &font_directory,
            reinterpret_cast<const uint8_t*>(options) +
                offsetof(cdtr_context_options, font_directory_utf8),
            sizeof(font_directory)
        );
    }
    if (font_directory != nullptr && *font_directory != '\0') {
        const cdtr_result fonts = initialize_bundled_font_collection(
            context, font_directory
        );
        if (fonts != CDTR_OK && require_custom_fonts) {
            delete context;
            return fonts;
        }
    } else if (require_custom_fonts) {
        delete context;
        return CDTR_ERROR_RENDERER_UNAVAILABLE;
    }
    if ((options->flags & CDTR_CONTEXT_PREFER_WARP) != 0u) {
        initialize_warp(context);
    }
    *output = context;
    return CDTR_OK;
}

void CDTR_CALL cdtr_destroy_context(cdtr_context* context) {
    delete context;
}

cdtr_backend CDTR_CALL cdtr_context_get_backend(const cdtr_context* context) {
    return is_context_thread(context) ? context->backend : CDTR_BACKEND_UNKNOWN;
}

cdtr_result CDTR_CALL cdtr_measure_utf8(
    cdtr_context* context,
    const cdtr_layout_request* request,
    cdtr_text_metrics* output
) {
    if (!is_context_thread(context) || output == nullptr ||
        output->struct_size < sizeof(cdtr_text_metrics)) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    try {
    ComPtr<IDWriteTextLayout> layout;
    const cdtr_result created = create_text_layout(context, request, layout);
    if (created != CDTR_OK) {
        return created;
    }

    DWRITE_TEXT_METRICS metrics{};
    DWRITE_OVERHANG_METRICS overhang{};
    HRESULT result = layout->GetMetrics(&metrics);
    if (FAILED(result)) {
        return result_from_hresult(result);
    }
    result = layout->GetOverhangMetrics(&overhang);
    if (FAILED(result)) {
        return result_from_hresult(result);
    }

    UINT32 line_count = 0;
    result = layout->GetLineMetrics(nullptr, 0, &line_count);
    if (result != E_NOT_SUFFICIENT_BUFFER && FAILED(result)) {
        return result_from_hresult(result);
    }
    std::vector<DWRITE_LINE_METRICS> lines(line_count);
    if (line_count > 0) {
        result = layout->GetLineMetrics(lines.data(), line_count, &line_count);
        if (FAILED(result)) {
            return result_from_hresult(result);
        }
    }

    const uint32_t struct_size = output->struct_size;
    *output = {};
    output->struct_size = struct_size;
    output->layout_width_px = metrics.widthIncludingTrailingWhitespace;
    output->layout_height_px = metrics.height;
    output->ink_left_px = metrics.left - overhang.left;
    output->ink_top_px = metrics.top - overhang.top;
    output->ink_width_px = std::max(
        0.0f, metrics.width + overhang.left + overhang.right
    );
    output->ink_height_px = std::max(
        0.0f, metrics.height + overhang.top + overhang.bottom
    );
    output->first_baseline_px = lines.empty() ? 0.0f : lines.front().baseline;
    output->line_count = line_count;
    return CDTR_OK;
    } catch (const std::bad_alloc&) {
        return CDTR_ERROR_OUT_OF_MEMORY;
    } catch (...) {
        return CDTR_ERROR_INTERNAL;
    }
}

cdtr_result CDTR_CALL cdtr_render_bgra8(
    cdtr_context* context,
    const cdtr_layout_request* request,
    cdtr_surface_bgra8* output
) {
    if (!is_context_thread(context) || output == nullptr ||
        output->struct_size < sizeof(cdtr_surface_bgra8) ||
        output->pixels == nullptr || output->width_px == 0 ||
        output->height_px == 0 || output->width_px > 32768u ||
        output->height_px > 32768u ||
        output->width_px > UINT32_MAX / 4u ||
        output->stride_bytes < output->width_px * 4u ||
        output->buffer_size_bytes <
            static_cast<uint64_t>(output->stride_bytes) * output->height_px) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    if (request == nullptr || request->struct_size < sizeof(cdtr_layout_request)) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }

    try {
    cdtr_layout_request bounded_request = *request;
    bounded_request.maximum_width_px = request->maximum_width_px > 0.0f
        ? std::min(request->maximum_width_px, static_cast<float>(output->width_px))
        : static_cast<float>(output->width_px);
    bounded_request.maximum_height_px = request->maximum_height_px > 0.0f
        ? std::min(request->maximum_height_px, static_cast<float>(output->height_px))
        : static_cast<float>(output->height_px);

    ComPtr<IDWriteTextLayout> layout;
    const cdtr_result created = create_text_layout(
        context, &bounded_request, layout
    );
    if (created != CDTR_OK) {
        return created;
    }
    if (context->backend == CDTR_BACKEND_D3D11_WARP) {
        const cdtr_result warp = render_d3d11_warp(
            context, layout.Get(), *request->style, output
        );
        if (warp == CDTR_OK) {
            return CDTR_OK;
        }
        context->backend = CDTR_BACKEND_WIC_CPU;
        context->d2d_context.Reset();
        context->d2d_device.Reset();
        context->d3d_immediate.Reset();
        context->d3d_device.Reset();
    }
    return render_wic_cpu(context, layout.Get(), *request->style, output);
    } catch (const std::bad_alloc&) {
        return CDTR_ERROR_OUT_OF_MEMORY;
    } catch (...) {
        return CDTR_ERROR_INTERNAL;
    }
}

#else

struct cdtr_context {
    uint32_t abi_version;
};

uint32_t CDTR_CALL cdtr_get_abi_version(void) { return CDTR_ABI_VERSION; }
const char* CDTR_CALL cdtr_get_build_id(void) { return kBuildId; }

cdtr_result CDTR_CALL cdtr_get_capabilities(cdtr_capabilities* output) {
    if (output == nullptr || output->struct_size < sizeof(cdtr_capabilities)) {
        return CDTR_ERROR_INVALID_ARGUMENT;
    }
    output->abi_version = CDTR_ABI_VERSION;
    output->flags = 0u;
    output->reserved = 0u;
    return CDTR_OK;
}

cdtr_result CDTR_CALL cdtr_create_context(
    const cdtr_context_options*, cdtr_context** output
) {
    if (output != nullptr) { *output = nullptr; }
    return CDTR_ERROR_RENDERER_UNAVAILABLE;
}

void CDTR_CALL cdtr_destroy_context(cdtr_context* context) { delete context; }
cdtr_backend CDTR_CALL cdtr_context_get_backend(const cdtr_context*) {
    return CDTR_BACKEND_UNKNOWN;
}
cdtr_result CDTR_CALL cdtr_measure_utf8(
    cdtr_context*, const cdtr_layout_request*, cdtr_text_metrics*
) { return CDTR_ERROR_RENDERER_UNAVAILABLE; }
cdtr_result CDTR_CALL cdtr_render_bgra8(
    cdtr_context*, const cdtr_layout_request*, cdtr_surface_bgra8*
) { return CDTR_ERROR_RENDERER_UNAVAILABLE; }

#endif
