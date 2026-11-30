from flask import Flask

app = Flask(__name__) # creates the application

@app.route("/") # points, what to do when the main page is oopening 
def home(): # returns html code to the browser
    return """
        <h1>Warranty Guard</h1>
        <p>Application setup is working!</p>
    """
