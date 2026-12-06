import Cocoa

let size = 1024
guard let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: size, pixelsHigh: size,
    bitsPerSample: 8, samplesPerPixel: 4,
    hasAlpha: true, isPlanar: false,
    colorSpaceName: .deviceRGB,
    bytesPerRow: 0, bitsPerPixel: 0
) else { exit(1) }

NSGraphicsContext.saveGraphicsState()
NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)

let pad: CGFloat = 90
let bgRect = NSRect(x: pad, y: pad, width: CGFloat(size) - 2*pad, height: CGFloat(size) - 2*pad)
let path = NSBezierPath(roundedRect: bgRect, xRadius: 195, yRadius: 195)
let grad = NSGradient(colors: [
    NSColor(calibratedRed: 0.0, green: 0.44, blue: 0.89, alpha: 1.0),
    NSColor(calibratedRed: 0.14, green: 0.75, blue: 0.48, alpha: 1.0)
])!
grad.draw(in: path, angle: -45)

let gloss = NSBezierPath(roundedRect: NSRect(x: pad+24, y: CGFloat(size)/2, width: CGFloat(size)-2*pad-48, height: CGFloat(size)/2-pad-24), xRadius: 160, yRadius: 160)
NSColor(white: 1.0, alpha: 0.10).setFill()
gloss.fill()

let para = NSMutableParagraphStyle()
para.alignment = .center
let mainAttrs: [NSAttributedString.Key: Any] = [
    .font: NSFont.systemFont(ofSize: 400, weight: .bold),
    .foregroundColor: NSColor.white,
    .paragraphStyle: para
]
NSAttributedString(string: "HP", attributes: mainAttrs).draw(in: NSRect(x: 0, y: 315, width: size, height: 480))

let subAttrs: [NSAttributedString.Key: Any] = [
    .font: NSFont.systemFont(ofSize: 112, weight: .semibold),
    .foregroundColor: NSColor(white: 1.0, alpha: 0.92),
    .paragraphStyle: para
]
NSAttributedString(string: "LOCAL", attributes: subAttrs).draw(in: NSRect(x: 0, y: 175, width: size, height: 150))

NSGraphicsContext.restoreGraphicsState()

guard let png = rep.representation(using: .png, properties: [:]) else { exit(1) }
try! png.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
