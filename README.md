CAMPUS CLUB PORTAL
==================

This website helps a campus club manage student and admin accounts, assigned work, attendance, messages, resignations, rejoining requests, and research papers.

WHAT YOU NEED
-------------
- Windows with Python installed
- A Gmail account that will send verification codes and account emails

FIRST-TIME SETUP
----------------
1. Open PowerShell in the folder containing app.py.
2. Run these commands:

   py -m venv .venv
   .\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.venv\Scripts\python.exe -m pip install Flask Flask-Login Flask-SQLAlchemy python-dotenv waitress

3. The project includes env.example. If you do not already have a .env file, copy env.example and name the copy exactly .env. If you already have a .env file, keep it and edit only the settings that need to change. Do not save it as .env.txt.

   PowerShell commands to make the copy only when .env does not exist and open it:

   if (-not (Test-Path .env)) { Copy-Item env.example .env }
   notepad .env

GMAIL EMAIL SETUP
-----------------
The site sends signup OTP codes and account emails through Gmail. Use the Gmail account that will send those emails.

1. Sign in to that Google Account.
2. Turn on 2-Step Verification in the account's Security settings.
3. Visit https://myaccount.google.com/apppasswords and create an App Password.
4. In the existing .env file, set EMAIL_ADDRESS to that Gmail address and EMAIL_APP_PASSWORD to the App Password.
5. Save .env as UTF-8 and restart the website if it is already running.

Example settings (replace the example values with your own):

   EMAIL_ADDRESS=your-sender@gmail.com
   EMAIL_APP_PASSWORD=your-16-character-app-password
   ADMIN_SIGNUP_CODE=choose-a-private-admin-signup-code
   BASE_URL=http://localhost:5000
   PORT=5000

Use the App Password instead of your normal Gmail password. The site removes spaces from the App Password automatically. Google may not offer App Passwords for some work or school accounts, accounts with Advanced Protection, or accounts using only security keys. Google's help page is https://support.google.com/accounts/answer/185833.

Keep .env private. It contains email credentials and the admin signup code. Do not send it to anyone or publish it online.

START THE WEBSITE
-----------------
In PowerShell, from the folder containing app.py, run:

   .\.venv\Scripts\python.exe .\app.py

On that computer, open http://localhost:5000 in your browser. Leave PowerShell open while using the site. To stop the site, press Ctrl+C in PowerShell. Stopping the site does not erase the saved information.

STUDENT SIGNUP AND USE
----------------------
1. Choose student signup and enter an enrolment number, mobile number, and email address.
2. Enter the OTP sent to the email address.
3. Complete the profile and save it.
4. Check email for the login username and generated password, then sign in.
5. Use Change Password from the side menu to replace the generated password.

Students can view their profile, assigned work, activity, messages, progress, and attendance. They can request a deadline extension, apply to resign or rejoin, and upload or browse research PDFs.

ADMIN SIGNUP AND USE
--------------------
1. Choose admin signup and enter a mobile number, email address, and the ADMIN_SIGNUP_CODE from .env.
2. Enter the OTP sent to the email address and complete the profile.
3. Check email for the login username and generated password, then sign in.
4. Use Change Password from the side menu to replace the generated password.

Admins can view and manage students, mark attendance, assign work, review requests, handle resignations and rejoining, summon students, reset a student's password, and browse research. A password reset creates a temporary password. Give it directly to the student and ask them to change it after signing in.

DATA AND BACKUPS
----------------
- club.db stores accounts, profiles, work, attendance, messages, and research details.
- uploads\research stores uploaded research PDFs. Each PDF can be up to 20 MB.
- secret.key protects login sessions. Keep the same file when backing up or moving the site.

To make a backup, stop the site and securely copy club.db, the uploads\research folder, secret.key, and .env. These files contain personal information and login-related secrets, so keep the backup private.

USING THE SITE FROM OTHER DEVICES
---------------------------------
The address http://localhost:5000 works only on the computer running the site. To use the site from other devices on the same Wi-Fi, use the computer's local network address and set BASE_URL to an address those devices can reach. To make the site available over the internet, host it on an internet-accessible server, use HTTPS, and set BASE_URL to the site's HTTPS address. If the site runs from your laptop, the laptop and app must stay on.
