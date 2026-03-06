import os
import json
import logging
import random
import re
from typing import List, Dict, Any
from dotenv import load_dotenv
from flask import Flask, request, jsonify, render_template

# --- KONTROLLERA BIBLIOTEK ---
try:
    from google import genai
except ImportError:
    print("*" * 60)
    print("KRITISKT FEL: Du saknar det nya Google GenAI-biblioteket!")
    print("Öppna din terminal och kör detta kommando:")
    print("pip install google-genai")
    print("*" * 60)
    exit(1)

# --- KONFIGURATION OCH LOGGNING ---
load_dotenv()
logging.basicConfig(level=logging.INFO, format='%(asctime)s - [LiL Prio Master] - %(message)s')
logger = logging.getLogger(__name__)

app = Flask(__name__)

# --- INTERAKTIV TRIAGE-MOTOR ---
class DynamicTriageEngine:
    def __init__(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            logger.critical("GEMINI_API_KEY saknas i .env!")
            raise ValueError("Du måste ha din API-nyckel i .env filen.")
        
        self.client = genai.Client(api_key=api_key)
        
        # Ber AI:n (Gemini) att poängsätta kön när servern startar
        logger.info("Ber AI:n generera och poängsätta 45 patienter till kön... (Detta kan ta några sekunder)")
        self.mock_queue: List[Dict[str, Any]] = self._generate_ai_scored_queue()

    def _generate_ai_scored_queue(self) -> List[Dict[str, Any]]:
        """Ber Gemini AI att hitta på symptom och sätta poäng på 45 patienter direkt via API:et."""
        try:
            prompt = (
                "Du är en överläkare. Skapa en lista med exakt 45 fiktiva patienter som sitter i väntrummet. "
                "Ge varje patient ett unikt symptom (korta meningar) och bedöm allvaret med ett poäng (score) mellan 1 och 100. "
                "Gör det medicinskt realistiskt: Max 3-5 stycken över 80 poäng (livsfara), ca 10 stycken mellan 50-79 poäng, "
                "och resten under 50 poäng (lindriga besvär). "
                "SVARA ENBART MED EN JSON-LISTA (ingen annan text):\n"
                "[\n"
                "  {\"id\": 1001, \"symptom\": \"Ont i halsen sedan igår\", \"score\": 15},\n"
                "  {\"id\": 1002, \"symptom\": \"Bröstsmärta med strålning mot vänster arm\", \"score\": 95}\n"
                "]"
            )
            
            response = self.client.models.generate_content(
                model="gemini-2.5-flash", 
                contents=prompt
            )
            
            # Regex för att extrahera JSON-listan säkert ifall AI:n lägger till text runt
            match = re.search(r'\[.*\]', response.text, re.DOTALL)
            
            if match:
                ai_queue = json.loads(match.group(0))
                # Sortera kön från högst poäng till lägst
                sorted_queue = sorted(ai_queue, key=lambda x: x.get("score", 0), reverse=True)
                logger.info(f"AI:n bedömde {len(sorted_queue)} patienter framgångsrikt!")
                return sorted_queue
            else:
                logger.error(f"Kunde inte tolka AI:ns svar: {response.text}")
                raise ValueError("AI svarade inte med en giltig JSON-lista.")
                
        except Exception as e:
            logger.error(f"Misslyckades att hämta AI-kö ({e}). Använder en statisk reservkö.")
            # En extremt enkel reservkö BARA om API:et kraschar vid uppstart
            return [{"id": 0, "symptom": "Okänt (Reserv)", "score": 50}] * 45

    def analyze_conversation(self, conversation_history: str) -> Dict[str, Any]:
        """AI:n analyserar chatten och extraherar resultatet säkert."""
        try:
            prompt = (
                "Du är en triage-överläkare på en akutmottagning. "
                "Läs konversationen med patienten nedan.\n\n"
                "DITT UPPDRAG:\n"
                "1. Fråga mer: Om du behöver mer info, ställ EN tydlig följdfråga.\n"
                "2. Diagnos: Om du har tillräckligt med info, gör en diagnos (anta värsta rimliga sjukdom vid tvivel).\n"
                "3. Ranka: Sätt allvarlighet 1-100 (100 = livsfara).\n"
                "4. Action: Välj 'ring_112' (>90), 'akuten_direkt' (75-90), eller 'vanta' (<75).\n\n"
                "SVARA ENBART MED ETT JSON-OBJEKT (absolut ingen annan text!):\n"
                "Exempel om du frågar mer: {\"status\": \"asking\", \"message\": \"Din följdfråga...\"}\n"
                "Exempel om du är klar: {\"status\": \"done\", \"condition\": \"Misstänkt Sjukdom\", \"score\": 85, \"action\": \"akuten_direkt\", \"message\": \"Berätta tydligt för patienten vilken sjukdom/skada du misstänker och ge ditt råd...\"}\n\n"
                f"Konversation hittills:\n{conversation_history}"
            )
            
            response = self.client.models.generate_content(
                model="gemini-2.5-flash", 
                contents=prompt
            )
            
            # --- BOMBSÄKER JSON-PARSNING ---
            raw_text = response.text
            match = re.search(r'\{.*\}', raw_text, re.DOTALL)
            
            if match:
                json_str = match.group(0)
                return json.loads(json_str)
            else:
                logger.error(f"Hittade ingen JSON. AI:n svarade: {raw_text}")
                return {"status": "error", "message": "AI:n svarade i fel format."}
            
        except Exception as e:
            logger.error(f"Krasch vid AI-anrop: {e}")
            return {"status": "error", "message": "Ett systemfel uppstod under analysen."}

    def place_in_queue(self, score: int) -> Dict[str, Any]:
        """Räknar ut plats i kön."""
        # Kollar nu mot dictionary-värdet "score" istället för hela objektet
        people_ahead = sum(1 for patient in self.mock_queue if patient["score"] >= score)
        return {
            "position": people_ahead + 1,
            "wait_time": (people_ahead + 1) * 6,
            "total_in_queue": len(self.mock_queue) + 1
        }

# Starta motorn
engine = DynamicTriageEngine()

# --- URL ROUTES ---

@app.route('/')
def home() -> str:
    return render_template('index.html')

@app.route('/api/triage', methods=['POST'])
def handle_triage() -> Any:
    data = request.get_json()
    
    if not data or 'history' not in data:
        return jsonify({"error": "Saknar konversationshistorik."}), 400

    ai_decision = engine.analyze_conversation(data['history'])

    if ai_decision.get("status") == "asking":
        return jsonify({
            "state": "asking",
            "ai_message": ai_decision.get("message", "Kan du beskriva dina symptom lite mer i detalj?")
        }), 200

    elif ai_decision.get("status") == "done":
        score = int(ai_decision.get("score", 10))
        stats = engine.place_in_queue(score)
        
        condition = ai_decision.get("condition", "Okänd diagnos")
        raw_message = ai_decision.get("message", "Bedömningen är färdig.")
        
        return jsonify({
            "state": "done",
            "ai_message": f"Jag misstänker: {condition}. {raw_message}",
            "suspected_condition": condition,
            "severity_score": score,
            "action_required": ai_decision.get("action", "vanta"),
            "position": stats['position'],
            "estimated_wait_minutes": stats['wait_time']
        }), 200

    return jsonify({"error": ai_decision.get("message", "Tekniskt fel.")}), 500

if __name__ == '__main__':
    app.run(debug=True, port=5000)