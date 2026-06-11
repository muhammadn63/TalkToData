import os
import sqlite3
from flask import Flask, render_template, request, jsonify
from openai import OpenAI
from dotenv import load_dotenv

# Load environment variables from the .env file
load_dotenv()

app = Flask(__name__)

# Initialize OpenAI Client
client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))

DB_FILE = "chinook.db"

def get_db_schema():
    # Minified map of the real Chinook database tables for the AI
    return """
    Customer(CustomerId PK, FirstName, LastName, Country, SupportRepId FK);
    Employee(EmployeeId PK, FirstName, LastName, Title);
    Invoice(InvoiceId PK, CustomerId FK, InvoiceDate, Total, BillingCountry);
    InvoiceLine(InvoiceLineId PK, InvoiceId FK, TrackId FK, UnitPrice, Quantity);
    Track(TrackId PK, Name, AlbumId FK, GenreId FK, Composer, Milliseconds, Bytes, UnitPrice);
    Album(AlbumId PK, Title, ArtistId FK);
    Artist(ArtistId PK, Name);
    Genre(GenreId PK, Name);
    """
    
@app.route('/')
def index():
    return render_template('index.html')

@app.route('/generate-and-run', methods=['POST'])
def generate_and_run():
    data = request.json
    user_question = data.get('question')
    
    if not user_question:
        return jsonify({"error": "Question is required"}), 400

    # 1. Ask OpenAI to generate the SQL
    system_prompt = f"SQLite generator. Schema: {get_db_schema()}. Return ONLY raw executable SQL string code. No markdown, no prose."
    
    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini", # Cost-effective and excellent at text-to-SQL tasks
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_question}
            ],
            temperature=0 # Keep it highly predictable and precise
        )
        generated_sql = response.choices[0].message.content.strip()
    except Exception as e:
        return jsonify({"error": f"AI Generation failed: {str(e)}"}), 500

    # 2. Run the generated SQL against the local DB (WITH SECURITY GUARDRAIL)
    try:
        # Convert to uppercase to make malicious keyword matching foolproof
        sql_upper = generated_sql.upper()
        
        # Blacklist destructive DDL and DML SQL commands
        forbidden_keywords = ["DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE"]
        
        for keyword in forbidden_keywords:
            if keyword in sql_upper:
                return jsonify({
                    "sql": generated_sql,
                    "error": f"Security Blocked: Destructive command '{keyword}' detected. This interface is strictly Read-Only."
                }), 403

        # If it passes the firewall check, run it safely!
        conn = sqlite3.connect(DB_FILE)
        conn.row_factory = sqlite3.Row # Allows accessing columns by name like a dictionary
        cursor = conn.cursor()
        
        cursor.execute(generated_sql)
        rows = cursor.fetchall()
        
        # Format the results into a list of dicts for the frontend JSON
        results = [dict(row) for row in rows]
        columns = list(results[0].keys()) if results else []
        
        conn.close()
        
        return jsonify({
            "sql": generated_sql,
            "columns": columns,
            "data": results
        })

    except Exception as e:
        return jsonify({
            "sql": generated_sql,
            "error": f"Database execution error: {str(e)}"
        }), 400

if __name__ == '__main__':
    app.run(debug=True, port=5001)