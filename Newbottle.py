def main():
    app = Application.builder().token(BOT_TOKEN).build()

    # Keep your existing command handlers above this line
    # or register them here.

    app.run_polling()


if __name__ == "__main__":
    main()