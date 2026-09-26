import re

path = '/home/morior-invictus/.npm/_npx/86170c4cd1c5da32/node_modules/playwright-core/lib/coreBundle.js'
with open(path, 'r', encoding='utf-8') as f:
    text = f.read()

text = text.replace('browser.launchOptions.channel = undefined;', 'browser.launchOptions.channel = "chrome";')
text = text.replace('return { channel: channel ?? undefined', 'return { channel: channel ?? "chrome"')

with open(path, 'w', encoding='utf-8') as f:
    f.write(text)
