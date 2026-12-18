import Foundation
import Vision

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
let supported = try request.supportedRecognitionLanguages()
let preferred = ["zh-Hans", "en-US"].filter { supported.contains($0) }
if !preferred.isEmpty {
    request.recognitionLanguages = preferred
}
let image = URL(fileURLWithPath: CommandLine.arguments[1])
try VNImageRequestHandler(url: image).perform([request])
for observation in request.results ?? [] {
    if let text = observation.topCandidates(1).first?.string {
        print(text)
    }
}
