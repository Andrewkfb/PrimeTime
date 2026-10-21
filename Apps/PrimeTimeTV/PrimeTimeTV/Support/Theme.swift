import PrimeTimeCore
import SwiftUI

/// Colors and surfaces from the Apple TV mockup. The screen is 1920 × 1080 points, so the mockup's
/// pixel sizes are used as points directly.
enum Theme {
    static let page = Color(red: 0.024, green: 0.027, blue: 0.039)
    static let ink = Color(red: 0.961, green: 0.961, blue: 0.969)
    static let ink2 = Color(red: 0.922, green: 0.922, blue: 0.961).opacity(0.72)
    static let ink3 = Color(red: 0.922, green: 0.922, blue: 0.961).opacity(0.46)
    static let ink4 = Color(red: 0.922, green: 0.922, blue: 0.961).opacity(0.24)
    static let live = Color(red: 1, green: 0.271, blue: 0.227)
    static let now = Color(red: 1, green: 0.216, blue: 0.373)
    static let star = Color(red: 1, green: 0.839, blue: 0.039)
    static let starOnLight = Color(red: 0.78, green: 0.569, blue: 0)
    static let ok = Color(red: 0.188, green: 0.82, blue: 0.345)
    static let error = Color(red: 1, green: 0.541, blue: 0.502)
    static let focus = ink
    static let focusInk = Color(red: 0.047, green: 0.047, blue: 0.059)
    static let cell = Color.white.opacity(0.075)

    static let brand = LinearGradient(
        colors: [Color(red: 1, green: 0.416, blue: 0.239), Color(red: 1, green: 0.176, blue: 0.435), Color(red: 0.478, green: 0.235, blue: 0.918)],
        startPoint: .topLeading, endPoint: .bottomTrailing)
}

extension Color {
    /// `#rrggbb`.
    init(hex: String) {
        let value = UInt32(hex.dropFirst(), radix: 16) ?? 0
        self.init(red: Double((value >> 16) & 0xFF) / 255, green: Double((value >> 8) & 0xFF) / 255,
                  blue: Double(value & 0xFF) / 255)
    }
}

/// The frosted panels used for the banner, keypad, pills and toasts.
struct GlassBackground: ViewModifier {
    var cornerRadius: CGFloat

    func body(content: Content) -> some View {
        content
            .background {
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .fill(.ultraThinMaterial)
                    .overlay {
                        RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                            .fill(LinearGradient(colors: [.white.opacity(0.14), .white.opacity(0.03)], startPoint: .top, endPoint: .center))
                    }
                    .overlay {
                        RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                            .strokeBorder(.white.opacity(0.13), lineWidth: 1.5)
                    }
                    .shadow(color: .black.opacity(0.45), radius: 40, y: 26)
            }
    }
}

extension View {
    func glass(cornerRadius: CGFloat) -> some View { modifier(GlassBackground(cornerRadius: cornerRadius)) }

    /// The white focused look the mockup uses for custom-focus elements (banner buttons, guide cells, keys).
    func focusLook(_ focused: Bool, cornerRadius: CGFloat, scale: CGFloat = 1.06) -> some View {
        self
            .foregroundStyle(focused ? Theme.focusInk : Theme.ink)
            .background(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .fill(focused ? AnyShapeStyle(Theme.focus) : AnyShapeStyle(Color.white.opacity(0.13))))
            .scaleEffect(focused ? scale : 1)
            .shadow(color: .black.opacity(focused ? 0.4 : 0), radius: 17, y: 12)
            .animation(.easeOut(duration: 0.2), value: focused)
    }
}

/// A rating such as TV-14 or PG-13 in an outlined chip.
struct RatingChip: View {
    var text: String
    var body: some View {
        Text(text)
            .font(.system(size: 19, weight: .bold))
            .padding(.horizontal, 10).padding(.vertical, 3)
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(.white.opacity(0.32), lineWidth: 1.5))
            .foregroundStyle(Theme.ink2)
    }
}

/// The PrimeTime mark: a play triangle on the brand gradient.
struct BrandMark: View {
    var size: CGFloat
    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
            .fill(Theme.brand)
            .overlay {
                PlayTriangle().fill(.white.opacity(0.95))
                    .frame(width: size * 0.36, height: size * 0.44)
                    .offset(x: size * 0.04)
            }
            .frame(width: size, height: size)
    }
}

struct PlayTriangle: Shape {
    func path(in rect: CGRect) -> Path {
        Path { path in
            path.move(to: CGPoint(x: rect.minX, y: rect.minY))
            path.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
            path.addLine(to: CGPoint(x: rect.minX, y: rect.maxY))
            path.closeSubpath()
        }
    }
}

enum Format {
    static func time(_ date: Date) -> String { date.formatted(date: .omitted, time: .shortened) }

    /// "m:ss" or "h:mm:ss".
    static func clock(_ seconds: TimeInterval) -> String {
        let total = max(0, Int(seconds.rounded()))
        let h = total / 3600, m = total % 3600 / 60, s = total % 60
        return h > 0 ? String(format: "%d:%02d:%02d", h, m, s) : String(format: "%d:%02d", m, s)
    }

    /// "1 hr 5 min", "25 min", or "under a minute".
    static func span(_ seconds: TimeInterval) -> String {
        let minutes = Int((seconds / 60).rounded(.up))
        guard minutes > 0 else { return "under a minute" }
        if minutes < 60 { return "\(minutes) min" }
        return minutes % 60 == 0 ? "\(minutes / 60) hr" : "\(minutes / 60) hr \(minutes % 60) min"
    }

    static func runtime(_ airing: Airing) -> String { span(airing.end.timeIntervalSince(airing.start)) }

    /// "Today", "Tomorrow" or the weekday.
    static func day(_ date: Date, calendar: Calendar = .current) -> String {
        if calendar.isDateInToday(date) { return "Today" }
        if calendar.isDateInTomorrow(date) { return "Tomorrow" }
        return date.formatted(.dateTime.weekday(.wide))
    }
}

extension Airing {
    /// The second line used in the banner, guide cells and preview.
    var detailLine: String {
        switch kind {
        case "episode": return subtitle ?? ""
        case "movie": return [year.map(String.init), Format.runtime(self)].compactMap { $0 }.joined(separator: " · ")
        default: return subtitle ?? Format.runtime(self)
        }
    }

    /// How a toast names it: the episode's title, or the program's.
    var shortName: String {
        if kind == "episode", let subtitle, let title = subtitle.components(separatedBy: " · ").last { return title }
        return title
    }
}
