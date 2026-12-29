import secrets
import string

# No "-" or "_": chat apps tend to cut them off the end of a link.
ALPHABET = string.ascii_letters + string.digits
CODE_LENGTH = 10


def new_public_code():
    """A random code for a link people share: 62^10, so links can't be walked."""
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
