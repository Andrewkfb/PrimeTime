import SwiftUI

/// First run, or Settings → Server: the PrimeTime server's address, remembered on this Apple TV.
struct ServerSetupView: View {
    let model: AppModel
    @State private var address = ""
    @State private var discovery = ServerDiscovery()
    @State private var error: String?

    var body: some View {
        VStack(spacing: 34) {
            BrandMark(size: 140)
            Text("Connect to PrimeTime").font(.system(size: 56, weight: .heavy))
            Text("Enter the address of the PrimeTime server on your network, such as 192.168.1.20:8090.")
                .font(.system(size: 28)).foregroundStyle(Theme.ink2).multilineTextAlignment(.center)
            TextField("Server address", text: $address)
                .keyboardType(.URL)
                .textContentType(.URL)
                .autocorrectionDisabled()
                .frame(width: 900)
                .onSubmit(connect)
            HStack(spacing: 30) {
                Button("Connect", action: connect)
                if model.api != nil { Button("Cancel") { model.screen = .settings } }
            }
            if !discovery.servers.isEmpty {
                ScrollView(.horizontal) {
                    HStack(spacing: 24) {
                        ForEach(discovery.servers, id: \.address) { server in
                            Button(server.name) { address = server.address; connect() }
                        }
                    }
                }.frame(maxWidth: 900, maxHeight: 100)
            }
            Text(discovery.message).font(.system(size: 22)).foregroundStyle(Theme.ink2)
            if let error { Text(error).font(.system(size: 26)).foregroundStyle(Theme.error) }
        }
        .frame(maxWidth: 1300)
        .foregroundStyle(Theme.ink)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Theme.page)
        .onAppear { address = model.serverAddress; discovery.start() }
        .onDisappear { discovery.stop() }
        .onExitCommand { if model.api != nil { model.screen = .settings } }
    }

    private func connect() {
        error = model.connect(address: address)
    }
}

struct ConnectingView: View {
    let model: AppModel

    var body: some View {
        VStack(spacing: 34) {
            BrandMark(size: 140)
            if let error = model.connectionError {
                Text("Can't connect").font(.system(size: 56, weight: .heavy))
                Text(error).font(.system(size: 28)).foregroundStyle(Theme.ink2).multilineTextAlignment(.center).frame(maxWidth: 1300)
                HStack(spacing: 30) {
                    Button("Try Again") { model.retry() }
                    Button("Change Server") { model.screen = .setup }
                }
            } else {
                Text("PrimeTime").font(.system(size: 56, weight: .heavy))
                ProgressView()
            }
        }
        .foregroundStyle(Theme.ink)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Theme.page)
    }
}
