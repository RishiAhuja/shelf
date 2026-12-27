import Foundation

// A Finder extension has no main function of its own. Foundation starts it and creates ShelfFinder.
@_silgen_name("NSExtensionMain")
private func extensionMain(_ count: Int32, _ arguments: UnsafeMutablePointer<UnsafeMutablePointer<CChar>?>) -> Int32

exit(extensionMain(CommandLine.argc, CommandLine.unsafeArgv))
