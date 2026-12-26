#!/bin/sh
# Rebuild the committed stylesheet. Run after changing templates or input.css.
npx tailwindcss -c tailwind.config.js -i static_src/input.css -o tracker/static/tracker/css/app.css --minify
