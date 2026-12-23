/** @type {import('tailwindcss').Config} */
export default {
  content: ["./src/templates/**/*.html", "./src/static/js/**/*.js", "./src/**/*.py"],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Inter", "system-ui", "-apple-system", "sans-serif"],
      },
      colors: {
        navy: {
          950: "#05080F",
          900: "#0A0E1A",
          800: "#0F1629",
          700: "#141D33",
          600: "#192340",
          500: "#1E2D50",
        },
        ocean: {
          600: "#1565C0",
          500: "#2E8EF7",
          400: "#5BA7F9",
          300: "#93C5FD",
        },
        wave: {
          500: "#39D5C8",
          400: "#5DDDD5",
          300: "#99EDE8",
        },
        amber: {
          500: "#F5B83D",
          400: "#F8C960",
        },
      },
      opacity: {
        2: "0.02",
        3: "0.03",
        4: "0.04",
        6: "0.06",
        8: "0.08",
      },
    },
  },
  plugins: [],
};
