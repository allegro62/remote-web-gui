making the enviornment ready for the server
--------------------------------------------
unzip the code directory
cd to code directory
python -m venv .

Install the dependencies
------------------------------------
pip install -r requirements.txt 


Create public and private keys
--------------------------------------
openssl req -x509 -newkey rsa:4096 -keyout key.pem -out cert.pem -days 365 -nodes -subj "/CN=192.168.42.33"

