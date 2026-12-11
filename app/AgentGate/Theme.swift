import SwiftUI
import UIKit

enum Theme {
    static let accent = Color(red: 1, green: 0.353, blue: 0.122)
    static let page = dynamic(light: 0xF6F5F3, dark: 0x0B0A09)
    static let card = dynamic(light: 0xFFFFFF, dark: 0x1A1816)
    static let fill = dynamic(light: 0xEFEDEA, dark: 0x2A2724)
    static let ink = dynamic(light: 0x161412, dark: 0xF4F2EF)
    static let muted = dynamic(light: 0x6E6A65, dark: 0x9C978F)
    static let raised = dynamic(light: 0xFFFFFF, dark: 0x2A2724)
    static let sheet = dynamic(light: 0xF6F5F3, dark: 0x1A1816)
    static let live = dynamic(light: 0xFFEDE4, dark: 0x2E1B12)

    static let cardRadius: CGFloat = 28
    static let buttonRadius: CGFloat = 12

    private static func dynamic(light: UInt32, dark: UInt32) -> Color {
        Color(UIColor { $0.userInterfaceStyle == .dark ? rgb(dark) : rgb(light) })
    }

    private static func rgb(_ v: UInt32) -> UIColor {
        UIColor(red: CGFloat((v >> 16) & 0xFF) / 255, green: CGFloat((v >> 8) & 0xFF) / 255, blue: CGFloat(v & 0xFF) / 255, alpha: 1)
    }
}

struct CardBackground: ViewModifier {
    var color: Color = Theme.card

    func body(content: Content) -> some View {
        content
            .padding(16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(color, in: RoundedRectangle(cornerRadius: Theme.cardRadius, style: .continuous))
            .shadow(color: .black.opacity(0.06), radius: 12, y: 4)
    }
}

extension View {
    func card(_ color: Color = Theme.card) -> some View { modifier(CardBackground(color: color)) }
}

struct GateButtonStyle: ButtonStyle {
    enum Kind { case primary, neutral }
    var kind: Kind = .neutral
    var height: CGFloat = 46

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 15, weight: .semibold))
            .lineLimit(1)
            .minimumScaleFactor(0.85)
            .frame(maxWidth: .infinity, minHeight: height)
            .foregroundStyle(foreground)
            .background(background, in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
            .scaleEffect(configuration.isPressed ? 0.96 : 1)
            .animation(.easeOut(duration: 0.22), value: configuration.isPressed)
            .contentShape(RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
    }

    private var foreground: Color {
        switch kind {
        case .primary: return .white
        case .neutral: return Theme.ink
        }
    }

    private var background: Color {
        switch kind {
        case .primary: return Theme.accent
        case .neutral: return Theme.fill
        }
    }
}

struct GateMark: View {
    var color: Color = Theme.accent

    var body: some View {
        Canvas { ctx, size in
            let s = min(size.width, size.height) / 1024
            var arch = Path()
            arch.move(to: CGPoint(x: 328 * s, y: 748 * s))
            arch.addLine(to: CGPoint(x: 328 * s, y: 512 * s))
            arch.addArc(center: CGPoint(x: 512 * s, y: 512 * s), radius: 184 * s, startAngle: .degrees(180), endAngle: .degrees(0), clockwise: false)
            arch.addLine(to: CGPoint(x: 696 * s, y: 748 * s))
            let k: CGFloat = 1024 / 472
            let shift = CGAffineTransform(scaleX: k, y: k).translatedBy(x: -276 * s, y: -276 * s)
            ctx.stroke(arch.applying(shift), with: .color(color), lineWidth: 104 * s * k)
            let dot = Path(ellipseIn: CGRect(x: 444 * s, y: 444 * s, width: 136 * s, height: 136 * s))
            ctx.fill(dot.applying(shift), with: .color(color))
        }
    }
}
