if __name__ == "__main__":
    import os
    import sys
    from .runtime_command import command, runtime_entry
    # An accidental direct `python -m lqw` inside a fixed directory must pass
    # the same verification as the app, worker, task and launch-agent entries.
    if runtime_entry() is not None:
        args = command(*sys.argv[1:])
        os.execv(args[0], args)
    from .launcher import main
    main()
