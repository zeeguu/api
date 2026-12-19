from zeeguu.core.emailer.zeeguu_mailer import ZeeguuMailer


def send_password_reset_email(to_email, code):
    body = "\r\n".join([
        "Hi there,",
        " ",
        "Please use this code to reset your password: " + str(code) + ".",
        " ",
        "Cheers,",
        "The Zeeguu Team"
    ])

    emailer = ZeeguuMailer('Reset your password', body, to_email)
    emailer.send()

def send_password_changed_notice(to_email):
    # Tells the owner when someone who had their session and password changed
    # it: every other device was logged out, and this says why.
    body = "\r\n".join([
        "Hi there,",
        " ",
        "The password of your Zeeguu account was just changed, and you were logged out on your other devices.",
        " ",
        "If you did not do this, use \"Forgot password\" on the login page to set a new one, or reply to this email and we will help you.",
        " ",
        "Cheers,",
        "The Zeeguu Team"
    ])

    emailer = ZeeguuMailer('Your Zeeguu password was changed', body, to_email)
    emailer.send()
