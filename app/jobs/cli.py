import typer

app = typer.Typer(
    name="myjcard-jobs",
    help="myjcard-jobs: scheduled maintenance commands of myjcard.",
    no_args_is_help=True,
    add_completion=False,
)


@app.callback()
def main() -> None:
    return None
