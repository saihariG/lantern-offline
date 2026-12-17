# Lantern Offline

A desktop chat app for Apple Silicon Macs. Run Qwen3.5 locally, ask questions about saved files and work on small coding tasks, even when the internet is down. There is no hosted inference service, account, API key or subscription.

## Run it

Use an Apple Silicon Mac with macOS 15 or later. Start with 4B on a 16 GB machine. Have at least 8 GB of free disk space for the default build, or 16 GB for both models. The first build needs internet access. Install Apple’s Command Line Tools with `xcode-select --install` if Git or Swift is missing.

In a private folder outside cloud sync, run the following in Terminal. Review the setup and build scripts before running them.

```bash
git clone https://github.com/saihariG/lantern-offline.git
cd lantern-offline
./setup.command
```

The first launch downloads about 3.1 GB of model files plus dependencies. The script compiles a local Mac app, verifies a temporary copy of [uv](https://github.com/astral-sh/uv/releases/tag/0.11.17), provisions private Python 3.12.13, installs pinned wheels and checks the model files against the manifests in `src`. No Homebrew, admin rights or changes to your shell profile are required.

**After setup**, open `Lantern/Lantern.app` in Finder or run `./setup.command` again. Keep the whole `Lantern` directory together, including `Engine` and `Projects`. You can move that directory out of the checkout before you start using it. The app is locally signed. You can also build without opening it by running `bash build.sh`.

### Optional first-build choices

Choose these options on your first run in place of the last command above. They can be combined.

| Command | Downloads |
| --- | --- |
| `./setup.command --with-guides` | 4B and four optional US preparedness PDFs from [Ready.gov](https://www.ready.gov/) |
| `./setup.command --9b` | Both 4B and 9B, about 9.1 GB of model files total |

The model weights are downloaded separately from the [4B MLX conversion](https://huggingface.co/mlx-community/Qwen3.5-4B-4bit/tree/0e7ffd5c629ef7719d4cbc04069232580bfa9d9c) and [9B MLX conversion](https://huggingface.co/mlx-community/Qwen3.5-9B-4bit/tree/8b2b98c00a6b4d291155e4890773ca8f769aee53). Models and dependencies retain their respective licenses. The source checkout contains no model weights or personal data.

Use **Preferences → Model** to switch if you installed both. Lantern starts with 4B, loads one model at a time and unloads it after two idle minutes. Two 9B trials on a busy 16 GB M4 Air triggered a macOS memory warning before a coding response completed. On a warning during 9B inference, Lantern stops the request and switches back to 4B for the next message. No automatic retries. This reduces risk but cannot guarantee responsiveness. The optional neuron lab is limited to 4B and disables tools.

## What works offline

- **Local chat** runs through MLX. **Think** drafts and checks an answer in two passes with tools off.
- **Projects** can search eligible local text, code and searchable PDFs. Choose one dedicated folder. Check answers against the files.
- **Team** takes turns planning, building and reviewing with the same model. It can propose file edits, launch a named Mac app or run small Python tests after approval. Inspect the changes. The built-in test tool supports standard-library `unittest` snapshots, up to 100 sources, 180 KB per file and 512 KB total. Use your normal build system to verify real changes.
- **Skills** are editable instruction templates. Set lasting preferences under **Preferences → Instructions**. Neither can grant permissions.
- **Memory** saves selected direct statements from new messages by default. Edit, pause or clear it in the sidebar. Saved memories are shared across projects and survive chat deletion.
- **Web** starts off. Public searches and HTTPS page reads need approval and a connection. Check every outgoing query for sensitive text. Search uses DuckDuckGo with an English Wikipedia fallback. The reader does not operate signed-in or interactive websites.

## Context and token usage

Click **Usage** for this chat, all chats, the previous seven calendar days and the conversation list. Click the context indicator at the top for the largest formatted input in the most recent measured turn.

![Example of the local token dashboard with simulated conversations](docs/usage.png)

*The screenshot uses synthetic data. Token counts describe model activity. Local API fees are zero. Hardware, storage, network downloads and electricity still have costs.*

- **Input** counts the entire formatted prompt for each call, including instructions, history, repeated or cached tokens, tool definitions and retrieved text. **Output** includes drafts, tool requests, planner and reviewer output, and generation stop tokens. It can exceed the visible text. Interrupted calls have partial counts and a request stopped before its first generated token may be absent.
- **One turn can involve many calls.** Think normally makes two calls. Team can make several calls while editing and testing. The cumulative total is independent of the context limit.
- **Input limits** are 6,400 tokens per call for regular chat and Think, and 8,192 for Team. A standard answer gets up to 1,536 additional generated tokens. The [4B](https://huggingface.co/Qwen/Qwen3.5-4B) and [9B](https://huggingface.co/Qwen/Qwen3.5-9B) model cards list a native 262,144-token window. Lantern deliberately uses much less to reduce memory and processing costs.
- **Automatic compaction** keeps up to 24 recent messages in full, dropping the oldest exchanges first when space runs short. It selects short excerpts from older messages using keywords, recency and decision cues. Selection is bounded and can miss important details. It may shorten tool results, omit all excerpts when space is tight or ask for a shorter request. Keep critical decisions in a project file. The chat view displays the latest 80 messages. Older saved messages remain in SQLite until you delete the chat.
- Counts begin with version 1.2. Deleted chats leave anonymous usage counts in totals. No previous usage is guessed. No usage data is sent to an analytics service.

## Private files and recovery

The local database in `Lantern/.local/chats.sqlite` contains history, skills, preferences, memory and usage. It has no application-level encryption. Previous file versions may be under `.local/Backups`. Keep secrets out of chats. Never publish your runtime directory. A launched app may have network access and permissions of its own.

Before going offline, quit Lantern and copy the entire runtime directory, your own projects, dependencies and original references to separate private storage. Disconnect networking, reopen the copy and ask for a fact in a saved file. Verify the original. For emergencies, rely on authoritative local guidance and alerts. An offline model cannot know current conditions.

## Troubleshooting and tests

- Re-run setup after interrupted downloads. Partial model files can resume. If a checksum fails, remove only the named failed download and retry. The builder skips optional PDFs whose hashes changed.
- Build upgrades in a fresh checkout. The installer leaves an existing runtime untouched. Back up private data before moving or updating it.
- No Full Disk Access, Accessibility or screen recording permission is required for normal chat. For blocked folders, review the specific folder under System Settings → Privacy & Security.
- Run the offline regression suite from the checkout with `python3 -IB -m unittest discover -s tests -v` using Python 3.12. No weights or network are needed for these tests.
