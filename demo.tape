# demo.tape: vhs recording script for docs/demo.gif
#
# Regenerate with vhs (https://github.com/charmbracelet/vhs), from the repo root:
#     vhs demo.tape
#
# vhs runs these commands in a real shell, so the output is captured live.
# demo/setup.sh serves a local page on 127.0.0.1:8765 and writes a one-entry
# ledger that points at it. Needs python3.

Output docs/demo.gif

Set Shell "bash"
Set FontSize 17
Set Width 1200
Set Height 620
Set Theme "Dracula"
Set Padding 20
Set TypingSpeed 40ms

Hide
Sleep 3s
Type "cd $(bash demo/setup.sh) && sleep 1 && clear" Enter
Sleep 3s
Show

# Beat 1: the partner said the link is up. Check it.
Type "# A partner said they linked us from their press page. Did they?" Enter
Sleep 800ms
Type "python3 backlink_ledger.py check" Enter
Sleep 2500ms
Type "grep '^| live' backlinks/summary.md" Enter
Sleep 5s

# Beat 2: their page changes and the link disappears.
Type "clear" Enter
Type "# Months later their page is redesigned and the link is gone." Enter
Sleep 800ms
Type "echo '<h1>Press</h1><p>New site, coming soon.</p>' > partner/press.html" Enter
Sleep 1s
Type "python3 backlink_ledger.py check" Enter
Sleep 2500ms
Type "grep '^| lost' backlinks/summary.md" Enter
Sleep 6s
