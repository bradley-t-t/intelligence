// Sends the stand-in service every setting Syntax offers for every model, and asks Claude Code and Codex for theirs.
import Foundation
@testable import Syntax

@main
struct ProbeService {
    static func main() async {
        setvbuf(stdout, nil, _IOLBF, 0)
        var tried = 0
        for provider in AssistantProviderConstants.providers where provider.place != .app {
            let address = "http://127.0.0.1:9917/\(provider.id)" + (provider.place == .local ? "/v1" : "")
            let service: any AssistantReplying = provider.kind == .messages
                ? MessagesAPIService(provider: provider, address: address, key: "k")
                : CompletionsAPIService(provider: provider, address: address, key: "k")
            guard let models = try? await service.models() else {
                print("FAILED \(provider.id): the list of models could not be read")
                continue
            }
            for model in models {
                for choices in combinations(model.options ?? ModelOptions()) {
                    tried += 1
                    await send(choices, to: model, through: service)
                }
            }
        }
        for provider in AssistantProviderConstants.providers where provider.place == .app { await list(provider) }
        print("TRIED \(tried)")
    }

    private static func combinations(_ options: ModelOptions) -> [ReplyChoices] {
        var all = [ReplyChoices()] + options.efforts.map { ReplyChoices(effort: $0) } + options.speeds.map { ReplyChoices(speed: $0) }
        if options.hasLength { all += ReplyLength.allCases.map { ReplyChoices(length: $0) } }
        if options.hasTemperature { all += [0, 1].map { ReplyChoices(temperature: $0) } }
        return all + options.efforts.flatMap { effort in
            options.speeds.map { ReplyChoices(effort: effort, speed: $0, length: options.hasLength ? .low : nil, temperature: options.hasTemperature ? 0.2 : nil) }
        }
    }

    private static func send(_ choices: ReplyChoices, to model: AssistantModel, through service: any AssistantReplying) async {
        let request = AssistantRequest(rules: "r", file: "f", turns: [.init(isUser: true, text: "hi")], choices: choices)
        var text = ""
        do {
            for try await event in service.reply(to: request, from: model) {
                if case .text(let part) = event { text += part }
            }
            if text != "Hello" { print("FAILED \(model.providerID) \(model.name): the reply was read as “\(text)”") }
        } catch {
            print("FAILED \(model.providerID) \(model.name): refused \(error.localizedDescription)")
        }
    }

    private static func list(_ provider: AssistantProvider) async {
        guard let path = ProcessInfo.processInfo.environment["PROGRAM_\(provider.address)"] else {
            return print("FAILED \(provider.id): the program is not on this Mac")
        }
        let environment = ProcessInfo.processInfo.environment
        let service = CommandModelService(provider: provider, program: URL(filePath: path), environment: environment)
        guard let models = await service.models(), models.contains(where: { !($0.options?.efforts.isEmpty ?? true) }) else {
            return print("FAILED \(provider.id): its list of models could not be read")
        }
        print("LISTED \(provider.id) \(models.count)")
    }
}
