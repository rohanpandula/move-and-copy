import AppKit
import SwiftUI

let blue = Color(red: 0.015, green: 0.45, blue: 0.975)
let ink = Color(red: 0.085, green: 0.1, blue: 0.135)
let muted = Color(red: 0.31, green: 0.34, blue: 0.39)
let green = Color(red: 0.04, green: 0.62, blue: 0.31)

struct CardShape: Shape {
    func path(in r: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: 0, y: 4))
        p.addQuadCurve(to: CGPoint(x: 4, y: 0), control: .zero)
        p.addLine(to: CGPoint(x: r.width - 10, y: 0))
        p.addLine(to: CGPoint(x: r.width, y: 10))
        p.addLine(to: CGPoint(x: r.width, y: r.height - 4))
        p.addQuadCurve(to: CGPoint(x: r.width - 4, y: r.height), control: CGPoint(x: r.width, y: r.height))
        p.addLine(to: CGPoint(x: 4, y: r.height))
        p.addQuadCurve(to: CGPoint(x: 0, y: r.height - 4), control: CGPoint(x: 0, y: r.height))
        p.closeSubpath()
        return p
    }
}
struct CardArt: View {
    var size: CGFloat = 54
    var body: some View {
        ZStack {
            CardShape().fill(
                LinearGradient(
                    colors: [Color(white: 0.29), Color(white: 0.06), Color(white: 0.19)],
                    startPoint: .topLeading, endPoint: .bottomTrailing))
            CardShape().stroke(.black.opacity(0.7), lineWidth: 1)
            CardShape().insetBorder()
            VStack(spacing: 2) {
                HStack(spacing: 1.25) {
                    ForEach(0..<8, id: \.self) { _ in
                        RoundedRectangle(cornerRadius: 0.8).fill(Color(red: 0.98, green: 0.81, blue: 0.39))
                            .frame(width: 2, height: 6)
                    }
                }.offset(x: -2, y: 1)
                Spacer()
                ZStack {
                    RoundedRectangle(cornerRadius: 2.2)
                        .fill(
                            LinearGradient(
                                colors: [Color.cyan, blue, Color.indigo], startPoint: .topLeading,
                                endPoint: .bottomTrailing))
                    Image(systemName: "mountain.2.fill").font(.system(size: 16)).foregroundStyle(.white)
                }.frame(width: 31, height: 26)
            }.padding(.bottom, 4).padding(.top, 3)
        }.frame(width: 39, height: 50).compositingGroup().shadow(
            color: .black.opacity(0.26), radius: 1.7, y: 2
        )
        .scaleEffect(size / 50).frame(width: size * 0.78, height: size)
    }
}
extension CardShape {
    func insetBorder() -> some View { self.stroke(.white.opacity(0.32), lineWidth: 0.7).padding(1) }
}
struct ButtonLook: ButtonStyle {
    var primary = false
    var height: CGFloat = 32
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.font(.system(size: 13, weight: primary ? .semibold : .medium))
            .foregroundStyle(primary ? .white : ink)
            .padding(.horizontal, 14).frame(maxWidth: .infinity).frame(height: height)
            .background(Capsule().fill(primary ? blue : Color.black.opacity(0.075)))
            .overlay(Capsule().stroke(.black.opacity(0.04), lineWidth: 0.7))
            .opacity(configuration.isPressed ? 0.66 : 1).contentShape(Capsule())
    }
}
struct Glass: ViewModifier {
    var radius: CGFloat = 26
    func body(content: Content) -> some View {
        content.foregroundStyle(ink)
            .background(
                RoundedRectangle(cornerRadius: radius, style: .continuous).fill(
                    LinearGradient(
                        colors: [
                            Color(white: 1).opacity(0.975),
                            Color(red: 0.953, green: 0.965, blue: 0.99).opacity(0.94),
                        ], startPoint: .topLeading, endPoint: .bottomTrailing))
            )
            .overlay(
                RoundedRectangle(cornerRadius: radius, style: .continuous).strokeBorder(
                    .white.opacity(0.85), lineWidth: 1.1)
            )
            .compositingGroup()
            .shadow(color: .black.opacity(0.17), radius: 19, y: 10)
            .shadow(color: .black.opacity(0.12), radius: 2, y: 1)
    }
}
enum Mode: Int, CaseIterable {
    case photos, videos, both
    var photosOn: Bool { self != .videos }
    var videosOn: Bool { self != .photos }
    var key: String { ["photo", "video", "both"][rawValue] }
}
struct Selection: View {
    @Binding var value: Mode
    var body: some View {
        HStack(spacing: 1) {
            ForEach(Mode.allCases, id: \.self) { item in
                Button {
                    value = item
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: ["photo", "video", "photo.on.rectangle.angled"][item.rawValue])
                            .font(.system(size: 12, weight: .medium))
                        Text(["Photos", "Videos", "Both"][item.rawValue]).font(
                            .system(size: 12.5, weight: value == item ? .semibold : .regular))
                    }.frame(maxWidth: .infinity).frame(height: 26)
                        .background(
                            RoundedRectangle(cornerRadius: 9).fill(value == item ? .white : .clear).shadow(
                                color: .black.opacity(value == item ? 0.16 : 0), radius: 1.5, y: 1)
                        ).contentShape(Rectangle())
                }.buttonStyle(.plain)
            }
        }.padding(3).background(Color.black.opacity(0.073), in: RoundedRectangle(cornerRadius: 11))
    }
}
struct ToggleRow: View {
    var text: String
    @Binding var on: Bool
    var body: some View {
        HStack {
            Text(text)
            Spacer()
            Button {
                on.toggle()
            } label: {
                Capsule().fill(on ? blue : Color.gray.opacity(0.37)).frame(width: 34, height: 20)
                    .overlay(alignment: on ? .trailing : .leading) {
                        Circle().fill(.white).padding(2).shadow(color: .black.opacity(0.13), radius: 1, y: 1)
                    }
            }.buttonStyle(.plain).accessibilityLabel(text)
        }.frame(height: 32)
    }
}
extension View {
    func insetBox() -> some View {
        self.padding(.horizontal, 12).padding(.vertical, 4).background(
            Color.black.opacity(0.045), in: RoundedRectangle(cornerRadius: 13))
    }
    func note() -> some View {
        self.font(.system(size: 12)).foregroundStyle(muted).lineSpacing(1.6).fixedSize(
            horizontal: false, vertical: true)
    }
}
