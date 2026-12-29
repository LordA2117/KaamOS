/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [
    "./templates/**/*.html",
    "./static/js/**/*.js",
  ],
  theme: {
    extend: {
      fontFamily: {
        sans: ["Manrope", "Inter", "ui-sans-serif", "system-ui", "sans-serif"],
      },
      colors: {
        brand: {
          50: "#f5f5ff",
          100: "#ececff",
          500: "#5b5ce2",
          600: "#4f50ca",
          700: "#4547b3",
        },
      },
    },
  },
  plugins: [],
};