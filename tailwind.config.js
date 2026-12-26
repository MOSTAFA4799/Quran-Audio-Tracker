const plugin = require("tailwindcss/plugin");

module.exports = {
  content: ["./tracker/templates/**/*.html", "./tracker/static/tracker/js/*.js"],
  safelist: [{ pattern: /^pct-(\d|[1-9]\d|100)$/ }],
  theme: {
    extend: {
      colors: {
        teal: { DEFAULT: "#0A6C74", dark: "#08565C" },
        aqua: "#4FD1C5",
        navy: "#0A2533",
        blue: "#1F5FA6",
        tint: "#E6F4F4",
      },
      fontFamily: {
        arabic: ["MSLabArabic", "system-ui", "sans-serif"],
        head: ["MSLabSora", "MSLabArabic", "sans-serif"],
        latin: ["MSLabManrope", "MSLabArabic", "sans-serif"],
      },
    },
  },
  plugins: [
    // CSP forbids inline style attributes, so percentages are classes: pct-0 .. pct-100.
    plugin(function ({ addComponents }) {
      const u = {};
      for (let i = 0; i <= 100; i++) u[`.pct-${i}`] = { "--pct": `${i}%` };
      addComponents(u);
    }),
  ],
};
