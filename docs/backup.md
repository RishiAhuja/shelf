# Backup to Keeps

Shelf can keep a copy of Downloads and Screenshots in Keeps, a private file library that you host yourself. The copy is one-way. Shelf never changes or deletes files on your Mac because of something in Keeps.

[Keeps](https://github.com/RishiAhuja/keeps) is a separate open-source project that runs in your own AWS account. Its readme explains [how to set it up](https://github.com/RishiAhuja/keeps#set-up-your-own). Without a Keeps library, this feature stays off and Shelf works as before.

## Turn it on

1. In Keeps, open **Backups → Connect a computer** and copy the code.
2. In Shelf, open **Settings → Backup**, choose the folders, and paste the code.
3. To see badges in Finder, click **Open Extension Settings…** and turn on Shelf.

The code holds a key that can only add to this Mac's backup. Shelf stores it in macOS Keychain.

## What the badges mean

| Badge | Meaning |
| --- | --- |
| Green tick | Keeps confirmed that it has this exact version |
| Blue arrow | Waiting to upload, or edited since the last upload |
| Grey lock | Kept on this Mac |
| Red mark | Couldn't be backed up. The reason is in **Settings → Backup** |

A folder gets a tick when everything in it that should be backed up is. Right-click a file for **Back Up to Keeps Now**, **Keep on This Mac**, or **Open in Keeps**.

## What stays on your Mac

- Your Personal folder, and files set to **Keep on this Mac**
- Files whose name or text looks like an identity, bank, tax or health document, a key, or a password
- Pictures and PDFs that Shelf can't read, such as PDFs with a password

Shelf reads the text in pictures and scanned PDFs on your Mac before it decides. The check uses patterns and can miss a private file, so mark anything important yourself. **Settings → Backup → Kept on this Mac** lists each file with its reason and lets you send one anyway.

Choosing **Keep on This Mac** stops future uploads. A copy that is already in Keeps stays there.

Shelf skips hidden files, unfinished downloads, apps, Photos libraries, and developer folders such as `node_modules`. It can't back up a file over 5 GB.

## How it works

- Shelf looks for changes every 20 seconds and waits until a file has been still for a minute. A file that keeps changing is uploaded at most every 15 minutes.
- Files are identified by SHA-256. Moving, renaming or filing something doesn't upload it again.
- The upload address only accepts bytes with the right fingerprint, so a file that changes in the middle is refused and sent again later.
- Without a connection, Shelf waits and tries again. It continues where it stopped after a restart.
- A file you delete stays in Keeps, marked as no longer on this Mac.

To get files back, open the folder in Keeps and click **Restore**. Your files are checked against their fingerprints as they are downloaded.

## Development

The service runs on `127.0.0.1` and the extension reads its token from Application Support. macOS loads an ad hoc signed extension, so development builds work without a paid certificate. Test with `python -m unittest tests.test_backup`.
