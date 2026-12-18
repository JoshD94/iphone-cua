import Combine
import SwiftUI

struct ContentView: View {
    @EnvironmentObject var store: Store
    @Environment(\.scenePhase) private var phase
    @State private var menuOpen = false

    private let ticker = Timer.publish(every: 3, on: .main, in: .common).autoconnect()

    private var requests: [GateRequest] { store.state?.requests ?? [] }
    private var asking: [GateRequest] {
        requests.filter { $0.status == "pending" || $0.status == "proposed" }.sorted { $0.at > $1.at }
    }
    private var scheduled: [GateRequest] {
        requests.filter { $0.status == "scheduled" }.sorted { ($0.start ?? 0) < ($1.start ?? 0) }
    }
    private var always: Bool { store.state?.mode == "always" }
    private var live: Bool { (store.state?.session?.until ?? 0) > Date().timeIntervalSince1970 }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(spacing: 12) {
                    header
                    content
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 32)
                .animation(.easeOut(duration: 0.22), value: store.state?.session?.rid)
                .animation(.easeOut(duration: 0.22), value: asking.map(\.id))
            }
            .scrollBounceBehavior(.always)
            .background(Theme.page.ignoresSafeArea())
            .refreshable { await store.refresh() }
            .onChange(of: store.focus) { _, id in
                guard let id else { return }
                withAnimation(.easeOut(duration: 0.22)) { proxy.scrollTo(id, anchor: .top) }
            }
        }
        .overlay(alignment: .topTrailing) { modeMenu }
        .overlay(alignment: .top) { toast }
        .task { await store.refresh() }
        .onReceive(ticker) { _ in if phase == .active { Task { await store.refresh() } } }
        .sheet(item: Binding(get: { store.scheduling.flatMap { id in requests.first { $0.id == id } } }, set: { store.scheduling = $0?.id })) { r in
            LaterSheet(request: r) { start in
                decide(r, "later", start: start)
                store.scheduling = nil
            }
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            GateMark().frame(width: 22, height: 22)
            Text("Agent Gate").font(.system(size: 22, weight: .semibold)).foregroundStyle(Theme.ink)
            Spacer()
            if always {
                HStack(spacing: 6) {
                    Circle().fill(Theme.accent).frame(width: 7, height: 7)
                    Text("Always allowed").font(.system(size: 13, weight: .medium)).foregroundStyle(Theme.ink)
                }
                .padding(.horizontal, 12)
                .frame(height: 36)
                .background(Theme.fill, in: Capsule())
                .accessibilityIdentifier("mode.always")
            }
            CircleButton(icon: "ellipsis") { withAnimation(.easeOut(duration: 0.18)) { menuOpen.toggle() } }
                .accessibilityIdentifier("menu")
        }
        .frame(height: 52)
        .padding(.top, 4)
    }

    @ViewBuilder private var modeMenu: some View {
        if menuOpen {
            ZStack(alignment: .topTrailing) {
                Color.black.opacity(0.001)
                    .ignoresSafeArea()
                    .onTapGesture { withAnimation(.easeOut(duration: 0.18)) { menuOpen = false } }
                VStack(spacing: 4) {
                    modeRow("ask", "Ask every time", "hand.raised")
                    modeRow("always", "Always allow", "lock.open")
                }
                .padding(6)
                .frame(width: 236)
                .background(Theme.raised, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
                .shadow(color: .black.opacity(0.16), radius: 24, y: 10)
                .padding(.top, 52)
                .padding(.trailing, 16)
                .transition(.opacity.combined(with: .scale(scale: 0.94, anchor: .topTrailing)))
            }
        }
    }

    private func modeRow(_ mode: String, _ title: String, _ icon: String) -> some View {
        let on = (store.state?.mode ?? "ask") == mode
        return Button {
            withAnimation(.easeOut(duration: 0.18)) { menuOpen = false }
            if !on { store.run { try await Gate.shared.setMode(mode) } }
        } label: {
            HStack(spacing: 12) {
                Image(systemName: icon).font(.system(size: 16)).frame(width: 20)
                Text(title).font(.system(size: 16, weight: .medium))
                Spacer()
                if on { Image(systemName: "checkmark").font(.system(size: 14, weight: .semibold)) }
            }
            .foregroundStyle(Theme.ink)
            .padding(.horizontal, 12)
            .frame(height: 48)
            .contentShape(Rectangle())
        }
        .buttonStyle(PressStyle())
        .accessibilityIdentifier("mode.\(mode)")
    }

    @ViewBuilder private var content: some View {
        if store.state == nil {
            if store.error != nil {
                EmptyState(icon: "antenna.radiowaves.left.and.right.slash", title: "Can't reach your Mac")
            }
        } else {
            if let s = store.state?.session, live {
                SessionCard(session: s) { store.run { try await Gate.shared.stop() } }
                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
            }
            ForEach(asking) { r in
                Group {
                    if r.status == "proposed" {
                        ProposalCard(request: r, quiet: live) { decide(r, $0) }
                    } else {
                        RequestCard(request: r, quiet: live, later: { store.scheduling = r.id }) { decide(r, $0, minutes: $1) }
                    }
                }
                .id(r.id)
                .transition(.opacity.combined(with: .move(edge: .top)))
            }
            ForEach(scheduled) { r in
                ScheduledCard(request: r) { decide(r, $0) }
            }
            if store.state?.session == nil && asking.isEmpty && scheduled.isEmpty {
                EmptyState(icon: always ? "lock.open" : "lock", title: "Nobody's asking")
            }
        }
    }

    @ViewBuilder private var toast: some View {
        if let e = store.error, store.state != nil {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.circle")
                Text(e).lineLimit(2)
            }
            .font(.system(size: 14, weight: .medium))
            .foregroundStyle(.white)
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(Color.black.opacity(0.85), in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
            .padding(.top, 56)
            .padding(.horizontal, 16)
            .transition(.opacity)
        }
    }

    private func decide(_ r: GateRequest, _ decision: String, minutes: Int? = nil, start: Date? = nil) {
        store.run { try await Gate.shared.decide(r.id, decision, minutes: minutes, start: start, tok: r.tok, exp: r.exp) }
    }
}

func dayName(_ d: Date) -> String {
    let cal = Calendar.current
    if cal.isDateInToday(d) { return "Today" }
    if cal.isDateInTomorrow(d) { return "Tomorrow" }
    return d.formatted(.dateTime.weekday(.abbreviated).day().month(.abbreviated).locale(Locale(identifier: "en_GB")))
}

func shortTime(_ t: Double) -> String {
    let d = Date(timeIntervalSince1970: t)
    return "\(dayName(d)), \(d.formatted(date: .omitted, time: .shortened))"
}

func duration(_ minutes: Int) -> String {
    if minutes % 60 == 0 { return minutes == 60 ? "1 hour" : "\(minutes / 60) hours" }
    if minutes > 60 { return "\(minutes / 60) h \(minutes % 60) min" }
    return "\(minutes) min"
}

struct SessionCard: View {
    let session: GateSession
    let stop: () -> Void
    @State private var stopReady = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Circle().fill(Theme.accent).frame(width: 8, height: 8)
                Text(session.agent).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink).lineLimit(1)
            }
            Text(session.reason).font(.system(size: 15)).foregroundStyle(Theme.ink).lineLimit(3)
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(timerInterval: Date()...max(Date(), Date(timeIntervalSince1970: session.until)), countsDown: true)
                    .font(.system(size: 28, weight: .semibold).monospacedDigit())
                    .foregroundStyle(Theme.ink)
                    .fixedSize()
                Text("left")
                    .font(.system(size: 15))
                    .foregroundStyle(Theme.muted)
            }
            Button("Stop", action: stop)
            .buttonStyle(GateButtonStyle(kind: .primary))
            .disabled(!stopReady)
            .opacity(stopReady ? 1 : 0.45)
            .accessibilityIdentifier("stop")
        }
        .card(Theme.live)
        .accessibilityIdentifier("session.active")
        .task(id: session.rid) {
            let wait = max(0, 1.5 - (Date().timeIntervalSince1970 - session.started))
            stopReady = wait <= 0
            if !stopReady {
                try? await Task.sleep(for: .seconds(wait))
                stopReady = true
            }
        }
    }
}

struct RequestCard: View {
    let request: GateRequest
    var quiet = false
    let later: () -> Void
    let decide: (String, Int?) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(request.agent).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink).lineLimit(1)
            Text(request.reason).font(.system(size: 15)).foregroundStyle(Theme.ink).lineLimit(4)
            Grid(horizontalSpacing: 8, verticalSpacing: 8) {
                GridRow {
                    Button("Allow 30 min") { decide("allow", 30) }.buttonStyle(GateButtonStyle(kind: quiet ? .neutral : .primary))
                        .accessibilityIdentifier("allow30")
                    Button("Allow 1 hour") { decide("allow", 60) }.buttonStyle(GateButtonStyle())
                }
                GridRow {
                    Button("Later", action: later).buttonStyle(GateButtonStyle())
                    Button("Deny") { decide("deny", nil) }.buttonStyle(GateButtonStyle())
                        .accessibilityIdentifier("deny")
                }
            }
            .padding(.top, 2)
        }
        .card()
    }
}

struct ProposalCard: View {
    let request: GateRequest
    var quiet = false
    let decide: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(request.agent).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink).lineLimit(1)
            Text(request.reason).font(.system(size: 15)).foregroundStyle(Theme.ink).lineLimit(4)
            When(start: request.start, minutes: request.minutes)
            VStack(spacing: 8) {
                Button("Schedule for then") { decide("accept") }.buttonStyle(GateButtonStyle(kind: quiet ? .neutral : .primary))
                HStack(spacing: 8) {
                    Button("Start now") { decide("now") }.buttonStyle(GateButtonStyle())
                    Button("Deny") { decide("deny") }.buttonStyle(GateButtonStyle())
                }
            }
            .padding(.top, 2)
        }
        .card()
    }
}

struct ScheduledCard: View {
    let request: GateRequest
    let decide: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(request.agent).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink).lineLimit(1)
            Text(request.reason).font(.system(size: 15)).foregroundStyle(Theme.ink).lineLimit(4)
            When(start: request.start, minutes: request.minutes)
            HStack(spacing: 8) {
                Button("Start now") { decide("now") }.buttonStyle(GateButtonStyle())
                Button("Cancel") { decide("cancel") }.buttonStyle(GateButtonStyle())
            }
            .padding(.top, 2)
        }
        .card()
    }
}

struct When: View {
    let start: Double?
    let minutes: Int

    var body: some View {
        Label("\(start.map(shortTime) ?? "Later") · \(duration(minutes))", systemImage: "clock")
            .font(.system(size: 15, weight: .medium))
            .foregroundStyle(Theme.ink)
    }
}

struct EmptyState: View {
    let icon: String
    let title: String

    var body: some View {
        VStack(spacing: 14) {
            Image(systemName: icon).font(.system(size: 40, weight: .ultraLight)).foregroundStyle(Theme.muted).frame(height: 48)
            Text(title).font(.system(size: 17, weight: .semibold)).foregroundStyle(Theme.ink)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 180)
        .accessibilityIdentifier("session.none")
    }
}

struct LaterSheet: View {
    let request: GateRequest
    let pick: (Date) -> Void
    @State private var showCustom = false
    @State private var detent = PresentationDetent.height(304)
    @State private var day = Calendar.current.startOfDay(for: Date())
    @State private var minute = LaterSheet.firstSlot()

    private static func firstSlot() -> Int {
        let c = Calendar.current.dateComponents([.hour, .minute], from: Date().addingTimeInterval(7200))
        return min(((c.hour ?? 0) * 60 + (c.minute ?? 0) + 14) / 15 * 15, 23 * 60 + 45)
    }

    private var presets: [(String, Date)] {
        let cal = Calendar.current
        let now = Date()
        var out: [(String, Date)] = [("In 1 hour", now.addingTimeInterval(3600))]
        if let nine = cal.date(bySettingHour: 21, minute: 0, second: 0, of: now), nine > now.addingTimeInterval(600) {
            out.append(("Tonight", nine))
        }
        if let tomorrow = cal.date(byAdding: .day, value: 1, to: now), let nine = cal.date(bySettingHour: 9, minute: 0, second: 0, of: tomorrow) {
            out.append(("Tomorrow morning", nine))
        }
        return out
    }

    private var days: [Date] {
        let cal = Calendar.current
        let today = cal.startOfDay(for: Date())
        return (0..<7).compactMap { cal.date(byAdding: .day, value: $0, to: today) }
    }

    private var chosen: Date { day.addingTimeInterval(Double(minute * 60)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Later").font(.system(size: 20, weight: .semibold)).foregroundStyle(Theme.ink)
                .padding(.bottom, 4)
            ForEach(presets, id: \.0) { p in
                Button { pick(p.1) } label: {
                    SheetRow(title: p.0, value: shortTime(p.1.timeIntervalSince1970))
                }
                .buttonStyle(PressStyle())
            }
            Button {
                withAnimation(.easeOut(duration: 0.22)) {
                    showCustom.toggle()
                    detent = .height(showCustom ? 476 : 304)
                }
            } label: {
                SheetRow(title: "Pick a time", icon: showCustom ? "chevron.up" : "chevron.down")
            }
            .buttonStyle(PressStyle())
            .accessibilityIdentifier("pick")
            if showCustom {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(days, id: \.self) { d in
                            Button { day = d } label: {
                                Text(dayName(d))
                                    .font(.system(size: 15, weight: .semibold))
                                    .foregroundStyle(d == day ? Theme.page : Theme.ink)
                                    .padding(.horizontal, 16)
                                    .frame(height: 46)
                                    .background(d == day ? Theme.ink : Theme.raised, in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
                            }
                            .buttonStyle(PressStyle())
                        }
                    }
                }
                .contentMargins(.horizontal, 20, for: .scrollContent)
                .padding(.horizontal, -20)
                HStack(spacing: 8) {
                    StepButton(icon: "minus") { minute = max(minute - 15, 0) }
                    Text(chosen.formatted(date: .omitted, time: .shortened))
                        .font(.system(size: 18, weight: .semibold).monospacedDigit())
                        .foregroundStyle(Theme.ink)
                        .frame(maxWidth: .infinity, minHeight: 46)
                        .background(Theme.raised, in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
                    StepButton(icon: "plus") { minute = min(minute + 15, 23 * 60 + 45) }
                }
                Button("Schedule") { pick(chosen) }
                    .buttonStyle(GateButtonStyle(kind: .primary))
                    .disabled(chosen < Date())
                    .opacity(chosen < Date() ? 0.4 : 1)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 20)
        .padding(.top, 30)
        .presentationDetents([.height(304), .height(476)], selection: $detent)
        .presentationCornerRadius(32)
        .presentationDragIndicator(.visible)
        .presentationBackground(Theme.sheet)
    }
}

struct SheetRow: View {
    let title: String
    var value: String?
    var icon: String?

    var body: some View {
        HStack {
            Text(title).font(.system(size: 16, weight: .semibold)).foregroundStyle(Theme.ink)
            Spacer()
            if let value { Text(value).font(.system(size: 15)).foregroundStyle(Theme.muted) }
            if let icon { Image(systemName: icon).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.muted) }
        }
        .padding(.horizontal, 16)
        .frame(height: 52)
        .background(Theme.raised, in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
        .contentShape(Rectangle())
    }
}

struct StepButton: View {
    let icon: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Theme.ink)
                .frame(width: 46, height: 46)
                .background(Theme.raised, in: RoundedRectangle(cornerRadius: Theme.buttonRadius, style: .continuous))
        }
        .buttonStyle(PressStyle())
    }
}

struct CircleButton: View {
    let icon: String
    var size: CGFloat = 36
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Theme.ink)
                .frame(width: size, height: size)
                .background(Theme.fill, in: Circle())
        }
        .buttonStyle(PressStyle())
    }
}

struct PressStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? 0.96 : 1)
            .animation(.easeOut(duration: 0.22), value: configuration.isPressed)
    }
}
