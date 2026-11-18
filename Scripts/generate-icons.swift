// Regenerates every platform icon from the masters in Branding/source.
// Usage (from the repo root): swift Scripts/generate-icons.swift
//
// The masters carry their own rounded corners and a transparent margin. tvOS image-stack back layers,
// the Android TV banner, Google Play listing art and the apple-touch-icon must be opaque, so those are
// cropped to the artwork and composited over the artwork's own corner colours. Platforms apply their own
// corner masks on top.
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
let source = root.appendingPathComponent("Branding/source")
let srgb = CGColorSpace(name: CGColorSpace.sRGB)!

struct Bitmap {
    let image: CGImage
    let pixels: [UInt8]
    var width: Int { image.width }
    var height: Int { image.height }
    func alpha(_ x: Int, _ y: Int) -> UInt8 { pixels[(y * width + x) * 4 + 3] }

    init(_ name: String) {
        let url = source.appendingPathComponent(name)
        guard let src = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(src, 0, nil) else { fatalError("Cannot read \(url.path)") }
        self.image = image
        var pixels = [UInt8](repeating: 0, count: image.width * image.height * 4)
        let ctx = CGContext(data: &pixels, width: image.width, height: image.height, bitsPerComponent: 8,
                            bytesPerRow: image.width * 4, space: srgb,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
        self.pixels = pixels
    }

    /// Bounding box of fully opaque pixels, in CoreGraphics (bottom-left origin) coordinates.
    var artBox: CGRect {
        var minX = width, minY = height, maxX = 0, maxY = 0
        for y in 0..<height { for x in 0..<width where alpha(x, y) == 255 {
            minX = min(minX, x); maxX = max(maxX, x); minY = min(minY, y); maxY = max(maxY, y)
        } }
        return CGRect(x: minX, y: height - 1 - maxY, width: maxX - minX + 1, height: maxY - minY + 1)
    }

    /// Colour of the artwork near each corner, where its own rounding starts (bottom-left origin order:
    /// bottom-left, bottom-right, top-left, top-right), so filled corners blend into the art.
    var cornerColors: [CGColor] {
        let box = artBox
        let top = height - Int(box.maxY), bottom = height - 1 - Int(box.minY) // row-major (top-left origin)
        let left = Int(box.minX), right = Int(box.maxX) - 1
        let dx = (right - left) / 8, dy = (bottom - top) / 8
        func average(_ points: [(Int, Int)]) -> CGColor {
            var sum = [0, 0, 0], count = 0
            for (x, y) in points {
                for py in (y - 2)...(y + 2) { for px in (x - 2)...(x + 2) {
                    let i = (py * width + px) * 4
                    guard pixels[i + 3] == 255 else { continue }
                    for c in 0..<3 { sum[c] += Int(pixels[i + c]) }; count += 1
                } }
            }
            return CGColor(colorSpace: srgb, components: sum.map { CGFloat($0) / CGFloat(max(count, 1)) / 255 } + [1])!
        }
        return [average([(left + dx, bottom - 3), (left + 3, bottom - dy)]),
                average([(right - dx, bottom - 3), (right - 3, bottom - dy)]),
                average([(left + dx, top + 3), (left + 3, top + dy)]),
                average([(right - dx, top + 3), (right - 3, top + dy)])]
    }
}

func context(_ w: Int, _ h: Int, opaque: Bool) -> CGContext {
    let info = opaque ? CGImageAlphaInfo.noneSkipLast : .premultipliedLast
    let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: srgb,
                        bitmapInfo: info.rawValue)!
    ctx.interpolationQuality = .high
    return ctx
}

func write(_ ctx: CGContext, _ path: String) {
    let url = root.appendingPathComponent(path)
    try! FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
    let dest = CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil)!
    CGImageDestinationAddImage(dest, ctx.makeImage()!, nil)
    guard CGImageDestinationFinalize(dest) else { fatalError("Cannot write \(path)") }
    print("  \(path) \(ctx.width)x\(ctx.height)")
}

/// Opaque: crop to the artwork, scale to cover w x h, fill uncovered corners with the nearby art colour.
func flattened(_ bitmap: Bitmap, _ w: Int, _ h: Int, _ path: String) {
    let ctx = context(w, h, opaque: true)
    let halfW = CGFloat(w) / 2, halfH = CGFloat(h) / 2
    for (i, color) in bitmap.cornerColors.enumerated() {
        ctx.setFillColor(color)
        ctx.fill(CGRect(x: CGFloat(i % 2) * halfW, y: CGFloat(i / 2) * halfH, width: halfW, height: halfH))
    }
    let box = bitmap.artBox
    let scale = max(CGFloat(w) / box.width, CGFloat(h) / box.height)
    let full = CGSize(width: CGFloat(bitmap.width) * scale, height: CGFloat(bitmap.height) * scale)
    let origin = CGPoint(x: (CGFloat(w) - box.width * scale) / 2 - box.minX * scale,
                         y: (CGFloat(h) - box.height * scale) / 2 - box.minY * scale)
    ctx.draw(bitmap.image, in: CGRect(origin: origin, size: full))
    write(ctx, path)
}

/// Transparent: crop to the artwork (dropping the soft shadow), fit centred in a square with padding.
func padded(_ bitmap: Bitmap, _ size: Int, fill: CGFloat, _ path: String) {
    let ctx = context(size, size, opaque: false)
    let box = bitmap.artBox
    let scale = CGFloat(size) * fill / max(box.width, box.height)
    guard let art = bitmap.image.cropping(to: CGRect(x: box.minX, y: CGFloat(bitmap.height) - box.maxY,
                                                     width: box.width, height: box.height)) else { fatalError() }
    let w = box.width * scale, h = box.height * scale
    ctx.draw(art, in: CGRect(x: (CGFloat(size) - w) / 2, y: (CGFloat(size) - h) / 2, width: w, height: h))
    write(ctx, path)
}

func clear(_ w: Int, _ h: Int, _ path: String) { write(context(w, h, opaque: false), path) }

let square = Bitmap("app-icon-1024.png")
let tvIcon = Bitmap("tv-icon-1280x768.png")
let tvBanner = Bitmap("tv-banner-1280x720.png")

print("tvOS")
let brand = "Apps/PrimeTimeTV/PrimeTimeTV/Assets.xcassets/App Icon & Top Shelf Image.brandassets"
for (stack, sizes) in [("App Icon.imagestack", [(1, 400, 240), (2, 800, 480)]),
                       ("App Icon - App Store.imagestack", [(1, 1280, 768)])] {
    for (scale, w, h) in sizes {
        flattened(tvIcon, w, h, "\(brand)/\(stack)/Back.imagestacklayer/Content.imageset/back@\(scale)x.png")
        // Flat artwork for now: the front layer is empty until layered art exists.
        clear(w, h, "\(brand)/\(stack)/Front.imagestacklayer/Content.imageset/front@\(scale)x.png")
    }
}

print("Android TV")
let res = "Apps/PrimeTimeAndroid/app/src/main/res"
for (density, size) in [("mdpi", 48), ("hdpi", 72), ("xhdpi", 96), ("xxhdpi", 144), ("xxxhdpi", 192)] {
    padded(square, size, fill: 0.92, "\(res)/mipmap-\(density)/ic_launcher.png")
}
for (density, scale) in [("mdpi", 1.0), ("hdpi", 1.5), ("xhdpi", 2.0), ("xxhdpi", 3.0)] {
    flattened(tvBanner, Int(320 * scale), Int(180 * scale), "\(res)/drawable-\(density)/banner.png")
}

print("Web")
padded(square, 64, fill: 1, "Public/favicon.png")
flattened(square, 180, 180, "Public/apple-touch-icon.png")

print("Store listings")
flattened(square, 512, 512, "Branding/store/google-play-icon-512.png")
flattened(tvBanner, 1280, 720, "Branding/store/google-play-tv-banner-1280x720.png")
