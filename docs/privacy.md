# Privacy

This is about the backup to Google Drive (`./setup.sh --backup`), which each person runs on their own computer with a Google client ID of their own.

- **What it accesses.** Only the files it made itself in your Google Drive. It cannot see your other files.
- **What it stores there.** One backup of your media server's settings, logins and books, encrypted on your computer before it is uploaded.
- **Who gets the data.** Nobody but you and Google, who stores the encrypted file. The makers of this project receive nothing.
- **How to end it.** Run `./setup.sh --backup off`, delete the folder `home-media-server-backup` in Google Drive, and remove the app's access in your [Google account](https://myaccount.google.com/connections).
