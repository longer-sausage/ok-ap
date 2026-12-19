from src.patches.linux_patch import install_linux_patch

# 见 docs/INTERFACE_LINUX.md §1.1
install_linux_patch()

from main import main  # noqa: E402

if __name__ == "__main__":
    main(debug=True)
