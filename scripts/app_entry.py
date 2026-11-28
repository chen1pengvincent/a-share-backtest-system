"""Dispatch frozen library helpers before parsing application CLI roles."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from lqw.launcher import main
    main()
