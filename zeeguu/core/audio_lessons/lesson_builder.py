"""
Lesson builder for combining individual audio lessons into daily lessons.
"""

import os
import random
from pydub import AudioSegment

from zeeguu.config import ZEEGUU_DATA_FOLDER
from zeeguu.core.model import DailyAudioLesson
from zeeguu.core.audio_lessons.lesson_script.voices import TEACHER, WOMAN
from zeeguu.logging import log

# Transition phrases the teacher says between meaning segments, per language.
TRANSITION_PHRASES = {
    "en": [
        "Now, let's listen to another dialogue.",
        "Let's move on to the next word.",
        "Time for another conversation.",
        "Let's continue with another word.",
        "Here's another dialogue for you.",
        "Let's practice another word now.",
    ],
    "da": [
        "Lad os nu lytte til en anden dialog.",
        "Lad os gå videre til det næste ord.",
        "Tid til en ny samtale.",
        "Lad os fortsætte med et nyt ord.",
        "Her er en ny dialog til dig.",
        "Lad os øve et nyt ord nu.",
    ],
    "de": [
        "Hören wir uns nun einen anderen Dialog an.",
        "Gehen wir zum nächsten Wort über.",
        "Zeit für ein neues Gespräch.",
        "Machen wir mit einem neuen Wort weiter.",
        "Hier ist ein weiterer Dialog für dich.",
        "Üben wir jetzt ein neues Wort.",
    ],
    "es": [
        "Ahora, escuchemos otro diálogo.",
        "Pasemos a la siguiente palabra.",
        "Es hora de otra conversación.",
        "Continuemos con otra palabra.",
        "Aquí tienes otro diálogo.",
        "Practiquemos otra palabra ahora.",
    ],
    "fr": [
        "Maintenant, écoutons un autre dialogue.",
        "Passons au mot suivant.",
        "Place à une autre conversation.",
        "Continuons avec un autre mot.",
        "Voici un autre dialogue pour toi.",
        "Pratiquons un autre mot maintenant.",
    ],
    "it": [
        "Ora, ascoltiamo un altro dialogo.",
        "Passiamo alla prossima parola.",
        "È il momento di un'altra conversazione.",
        "Continuiamo con un'altra parola.",
        "Ecco un altro dialogo per te.",
        "Esercitiamoci con un'altra parola.",
    ],
    "nl": [
        "Laten we nu naar een andere dialoog luisteren.",
        "Laten we verdergaan met het volgende woord.",
        "Tijd voor een nieuw gesprek.",
        "Laten we doorgaan met een ander woord.",
        "Hier is nog een dialoog voor je.",
        "Laten we nu een ander woord oefenen.",
    ],
    "pt": [
        "Agora, vamos ouvir outro diálogo.",
        "Vamos passar para a próxima palavra.",
        "Hora de outra conversa.",
        "Vamos continuar com outra palavra.",
        "Aqui está outro diálogo para ti.",
        "Vamos praticar outra palavra agora.",
    ],
    "sv": [
        "Nu ska vi lyssna på en annan dialog.",
        "Låt oss gå vidare till nästa ord.",
        "Dags för ett nytt samtal.",
        "Låt oss fortsätta med ett nytt ord.",
        "Här är en till dialog åt dig.",
        "Låt oss öva på ett nytt ord nu.",
    ],
    "pl": [
        "Teraz posłuchajmy kolejnego dialogu.",
        "Przejdźmy do następnego słowa.",
        "Czas na kolejną rozmowę.",
        "Kontynuujmy z kolejnym słowem.",
        "Oto kolejny dialog dla ciebie.",
        "Poćwiczmy teraz kolejne słowo.",
    ],
    "ro": [
        "Acum, să ascultăm un alt dialog.",
        "Să trecem la următorul cuvânt.",
        "E timpul pentru o altă conversație.",
        "Să continuăm cu un alt cuvânt.",
        "Iată un alt dialog pentru tine.",
        "Să exersăm acum un alt cuvânt.",
    ],
    "el": [
        "Τώρα, ας ακούσουμε έναν ακόμα διάλογο.",
        "Ας προχωρήσουμε στην επόμενη λέξη.",
        "Ώρα για μια ακόμα συνομιλία.",
        "Ας συνεχίσουμε με μια ακόμα λέξη.",
        "Ορίστε ένας ακόμα διάλογος για σένα.",
        "Ας εξασκήσουμε τώρα μια ακόμα λέξη.",
    ],
    "uk": [
        "А тепер послухаємо ще один діалог.",
        "Перейдемо до наступного слова.",
        "Час для ще однієї розмови.",
        "Продовжимо з іншим словом.",
        "Ось ще один діалог для тебе.",
        "Потренуймо ще одне слово.",
    ],
}


# Dialogue outro: wrap-up in the teacher's language (no word list talk)
DIALOGUE_OUTRO_PHRASES = {
    "en": ["That's the end of today's lesson. Come back tomorrow for a new conversation!"],
    "da": ["Det var slutningen på dagens lektion. Kom tilbage i morgen til en ny samtale!"],
    "de": ["Das war das Ende der heutigen Lektion. Komm morgen für ein neues Gespräch zurück!"],
    "es": ["Eso es todo por hoy. ¡Vuelve mañana para una nueva conversación!"],
    "fr": ["C'est la fin de la leçon d'aujourd'hui. Reviens demain pour une nouvelle conversation !"],
    "it": ["Questa è la fine della lezione di oggi. Torna domani per una nuova conversazione!"],
    "nl": ["Dat was het einde van de les van vandaag. Kom morgen terug voor een nieuw gesprek!"],
    "pt": ["Esta é a lição de hoje. Volta amanhã para uma nova conversa!"],
    "sv": ["Det var slutet på dagens lektion. Kom tillbaka imorgon för ett nytt samtal!"],
    "pl": ["To koniec dzisiejszej lekcji. Wróć jutro na nową rozmowę!"],
    "ro": ["Aceasta a fost lecția de astăzi. Revino mâine pentru o nouă conversație!"],
    "el": ["Αυτό ήταν το τέλος του σημερινού μαθήματος. Επέστρεψε αύριο για μια νέα συζήτηση!"],
    "uk": ["Це кінець сьогоднішнього уроку. Повертайся завтра на нову розмову!"],
}

# Outro phrases: congratulations + reminder about word list management.
OUTRO_PHRASES = {
    "en": [
        "Great job today! Remember, these words come from your study list. If you already know a word, you can mark it as learned during exercises, or remove it from your word list.",
        "Well done! The words in this lesson are from your saved words. If a word is too easy or you don't want to practice a particular meaning, mark it as learned or remove it from your list.",
        "Congratulations on completing this lesson! These are words from your study list. You can always mark a word as learned or remove it if you don't need to practice it anymore.",
    ],
    "da": [
        "Godt klaret i dag! Husk, at disse ord kommer fra din ordliste. Hvis du allerede kender et ord, kan du markere det som lært under øvelserne, eller fjerne det fra din ordliste.",
        "Flot arbejde! Ordene i denne lektion er fra dine gemte ord. Hvis et ord er for nemt, eller du ikke vil øve en bestemt betydning, kan du markere det som lært eller fjerne det fra din liste.",
        "Tillykke med at have gennemført denne lektion! Disse ord er fra din ordliste. Du kan altid markere et ord som lært eller fjerne det, hvis du ikke behøver at øve det mere.",
    ],
    "de": [
        "Gut gemacht heute! Denk daran, diese Wörter stammen aus deiner Lernliste. Wenn du ein Wort schon kennst, kannst du es bei den Übungen als gelernt markieren oder aus deiner Wortliste entfernen.",
        "Sehr gut! Die Wörter in dieser Lektion stammen aus deinen gespeicherten Wörtern. Wenn ein Wort zu einfach ist oder du eine bestimmte Bedeutung nicht üben möchtest, markiere es als gelernt oder entferne es aus deiner Liste.",
        "Herzlichen Glückwunsch zu dieser Lektion! Diese Wörter stammen aus deiner Lernliste. Du kannst ein Wort jederzeit als gelernt markieren oder entfernen, wenn du es nicht mehr üben musst.",
    ],
    "es": [
        "¡Buen trabajo hoy! Recuerda, estas palabras vienen de tu lista de estudio. Si ya conoces una palabra, puedes marcarla como aprendida durante los ejercicios, o eliminarla de tu lista.",
        "¡Muy bien! Las palabras de esta lección son de tus palabras guardadas. Si una palabra es demasiado fácil o no quieres practicar un significado en particular, márcala como aprendida o elimínala de tu lista.",
        "¡Felicidades por completar esta lección! Estas palabras son de tu lista de estudio. Siempre puedes marcar una palabra como aprendida o eliminarla si ya no necesitas practicarla.",
    ],
    "fr": [
        "Bon travail aujourd'hui ! N'oublie pas, ces mots viennent de ta liste d'étude. Si tu connais déjà un mot, tu peux le marquer comme appris pendant les exercices, ou le retirer de ta liste.",
        "Très bien ! Les mots de cette leçon viennent de tes mots sauvegardés. Si un mot est trop facile ou si tu ne veux pas pratiquer un sens en particulier, marque-le comme appris ou retire-le de ta liste.",
        "Félicitations pour cette leçon ! Ces mots viennent de ta liste d'étude. Tu peux toujours marquer un mot comme appris ou le retirer si tu n'as plus besoin de le pratiquer.",
    ],
    "it": [
        "Ottimo lavoro oggi! Ricorda, queste parole vengono dalla tua lista di studio. Se conosci già una parola, puoi segnarla come imparata durante gli esercizi, o rimuoverla dalla tua lista.",
        "Molto bene! Le parole di questa lezione vengono dalle tue parole salvate. Se una parola è troppo facile o non vuoi esercitarti su un significato specifico, segnala come imparata o rimuovila dalla tua lista.",
        "Complimenti per aver completato questa lezione! Queste parole vengono dalla tua lista di studio. Puoi sempre segnare una parola come imparata o rimuoverla se non hai più bisogno di esercitarla.",
    ],
    "nl": [
        "Goed gedaan vandaag! Onthoud dat deze woorden uit je woordenlijst komen. Als je een woord al kent, kun je het als geleerd markeren tijdens de oefeningen, of het uit je lijst verwijderen.",
        "Heel goed! De woorden in deze les komen uit je opgeslagen woorden. Als een woord te makkelijk is of je een bepaalde betekenis niet wilt oefenen, markeer het dan als geleerd of verwijder het uit je lijst.",
        "Gefeliciteerd met het afronden van deze les! Deze woorden komen uit je woordenlijst. Je kunt een woord altijd als geleerd markeren of verwijderen als je het niet meer hoeft te oefenen.",
    ],
    "pt": [
        "Bom trabalho hoje! Lembra-te, estas palavras vêm da tua lista de estudo. Se já conheces uma palavra, podes marcá-la como aprendida durante os exercícios, ou removê-la da tua lista.",
        "Muito bem! As palavras desta lição vêm das tuas palavras guardadas. Se uma palavra é demasiado fácil ou não queres praticar um significado em particular, marca-a como aprendida ou remove-a da tua lista.",
        "Parabéns por completares esta lição! Estas palavras vêm da tua lista de estudo. Podes sempre marcar uma palavra como aprendida ou removê-la se já não precisas de a praticar.",
    ],
    "sv": [
        "Bra jobbat idag! Kom ihåg att dessa ord kommer från din ordlista. Om du redan kan ett ord kan du markera det som lärt under övningarna, eller ta bort det från din lista.",
        "Mycket bra! Orden i den här lektionen kommer från dina sparade ord. Om ett ord är för lätt eller om du inte vill öva en viss betydelse, markera det som lärt eller ta bort det från din lista.",
        "Grattis till den här lektionen! Dessa ord kommer från din ordlista. Du kan alltid markera ett ord som lärt eller ta bort det om du inte behöver öva det längre.",
    ],
    "pl": [
        "Dobra robota! Pamiętaj, te słowa pochodzą z twojej listy do nauki. Jeśli znasz już jakieś słowo, możesz oznaczyć je jako nauczone podczas ćwiczeń, lub usunąć je ze swojej listy.",
        "Bardzo dobrze! Słowa w tej lekcji pochodzą z twoich zapisanych słów. Jeśli słowo jest zbyt łatwe lub nie chcesz ćwiczyć danego znaczenia, oznacz je jako nauczone lub usuń ze swojej listy.",
        "Gratulacje za ukończenie tej lekcji! Te słowa pochodzą z twojej listy do nauki. Zawsze możesz oznaczyć słowo jako nauczone lub usunąć je, jeśli nie musisz go już ćwiczyć.",
    ],
    "ro": [
        "Bravo azi! Ține minte, aceste cuvinte vin din lista ta de studiu. Dacă știi deja un cuvânt, îl poți marca ca învățat în timpul exercițiilor, sau îl poți elimina din lista ta.",
        "Foarte bine! Cuvintele din această lecție sunt din cuvintele tale salvate. Dacă un cuvânt este prea ușor sau nu vrei să exersezi un anumit sens, marchează-l ca învățat sau elimină-l din lista ta.",
        "Felicitări pentru completarea acestei lecții! Aceste cuvinte sunt din lista ta de studiu. Poți oricând marca un cuvânt ca învățat sau îl poți elimina dacă nu mai ai nevoie să-l exersezi.",
    ],
    "el": [
        "Μπράβο σήμερα! Θυμήσου, αυτές οι λέξεις προέρχονται από τη λίστα μελέτης σου. Αν ήδη ξέρεις μια λέξη, μπορείς να τη σημειώσεις ως μαθημένη κατά τη διάρκεια των ασκήσεων, ή να την αφαιρέσεις από τη λίστα σου.",
        "Πολύ καλά! Οι λέξεις σε αυτό το μάθημα προέρχονται από τις αποθηκευμένες λέξεις σου. Αν μια λέξη είναι πολύ εύκολη ή δεν θέλεις να εξασκήσεις μια συγκεκριμένη σημασία, σημείωσέ την ως μαθημένη ή αφαίρεσέ την από τη λίστα σου.",
        "Συγχαρητήρια για την ολοκλήρωση αυτού του μαθήματος! Αυτές οι λέξεις προέρχονται από τη λίστα μελέτης σου. Μπορείς πάντα να σημειώσεις μια λέξη ως μαθημένη ή να την αφαιρέσεις αν δεν χρειάζεται πλέον να την εξασκείς.",
    ],
    "uk": [
        "Чудова робота сьогодні! Пам'ятай, ці слова з твого списку для вивчення. Якщо ти вже знаєш слово, можеш позначити його як вивчене під час вправ, або видалити зі свого списку.",
        "Дуже добре! Слова в цьому уроці з твоїх збережених слів. Якщо слово занадто легке або ти не хочеш вивчати певне значення, познач його як вивчене або видали зі свого списку.",
        "Вітаю з завершенням цього уроку! Ці слова з твого списку для вивчення. Ти завжди можеш позначити слово як вивчене або видалити його, якщо більше не потрібно його вивчати.",
    ],
}


# Short positive closing IN THE LEARNED LANGUAGE — a bit of practice at the end!
CLOSING_PHRASES = {
    "en": ["Great job! See you next time.", "Well done! See you soon!", "You're doing great. See you next time!"],
    "da": ["Godt klaret! Vi ses næste gang.", "Flot arbejde! Vi ses snart!", "Du klarer det godt. Vi ses næste gang!"],
    "de": ["Gut gemacht! Bis zum nächsten Mal.", "Sehr gut! Bis bald!", "Du machst das toll. Bis zum nächsten Mal!"],
    "es": ["¡Buen trabajo! ¡Nos vemos la próxima vez!", "¡Muy bien! ¡Nos vemos pronto!", "¡Lo estás haciendo genial! ¡Hasta la próxima!"],
    "fr": ["Bon travail ! À la prochaine.", "Très bien ! À bientôt !", "Tu fais du super travail. À la prochaine !"],
    "it": ["Ottimo lavoro! Ci vediamo la prossima volta.", "Molto bene! A presto!", "Stai andando alla grande. Alla prossima!"],
    "nl": ["Goed gedaan! Tot de volgende keer.", "Heel goed! Tot snel!", "Je doet het geweldig. Tot de volgende keer!"],
    "pt": ["Bom trabalho! Até à próxima.", "Muito bem! Até breve!", "Estás a ir muito bem. Até à próxima!"],
    "sv": ["Bra jobbat! Vi ses nästa gång.", "Mycket bra! Vi ses snart!", "Du gör det jättebra. Vi ses nästa gång!"],
    "pl": ["Dobra robota! Do następnego razu.", "Bardzo dobrze! Do zobaczenia wkrótce!", "Świetnie ci idzie. Do następnego razu!"],
    "ro": ["Bravo! Ne vedem data viitoare.", "Foarte bine! Pe curând!", "Te descurci foarte bine. Pe data viitoare!"],
    "el": ["Μπράβο! Τα λέμε την επόμενη φορά.", "Πολύ καλά! Τα λέμε σύντομα!", "Τα πας υπέροχα. Τα λέμε την επόμενη φορά!"],
    "uk": ["Чудова робота! До наступного разу.", "Дуже добре! До зустрічі!", "Ти чудово справляєшся. До наступного разу!"],
}


# Dialogue intro: teacher explains the format before the dialogue plays
DIALOGUE_INTRO_PHRASES = {
    "en": ["First, listen to the whole conversation. Then, we'll practice the key phrases together."],
    "da": ["Først skal du lytte til hele samtalen. Bagefter øver vi de vigtigste sætninger sammen."],
    "de": ["Zuerst hörst du das ganze Gespräch. Danach üben wir die wichtigsten Sätze zusammen."],
    "es": ["Primero, escucha toda la conversación. Después, practicaremos las frases clave juntos."],
    "fr": ["D'abord, écoute toute la conversation. Ensuite, nous pratiquerons les phrases clés ensemble."],
    "it": ["Prima, ascolta tutta la conversazione. Poi, praticheremo le frasi chiave insieme."],
    "nl": ["Luister eerst naar het hele gesprek. Daarna oefenen we de belangrijkste zinnen samen."],
    "pt": ["Primeiro, ouve toda a conversa. Depois, vamos praticar as frases-chave juntos."],
    "sv": ["Lyssna först på hela samtalet. Sedan övar vi de viktigaste fraserna tillsammans."],
    "pl": ["Najpierw posłuchaj całej rozmowy. Potem przećwiczymy kluczowe zwroty razem."],
    "ro": ["Mai întâi, ascultă toată conversația. Apoi, vom exersa împreună expresiile cheie."],
    "el": ["Πρώτα, άκουσε ολόκληρη τη συζήτηση. Μετά, θα εξασκήσουμε τις βασικές φράσεις μαζί."],
    "uk": ["Спочатку послухай всю розмову. Потім ми разом попрактикуємо ключові фрази."],
}


class LessonBuilder:
    """Handles building complete daily lessons from individual segments."""

    def __init__(self):
        self.audio_dir = ZEEGUU_DATA_FOLDER + "/audio"
        self.daily_lessons_dir = os.path.join(self.audio_dir, "daily_lessons")

        # Create directory if it doesn't exist
        os.makedirs(self.daily_lessons_dir, exist_ok=True)

    def _synthesize_teacher_phrase(self, voice_synthesizer, teacher_language: str, text: str) -> AudioSegment:
        """Synthesize a short teacher phrase."""
        audio_path = voice_synthesizer.synthesize_segment(
            text=text,
            voice_type=TEACHER,
            language_code=teacher_language,
            speaking_rate=1.0,
            teacher_language=teacher_language,
            # The teacher speaks the learner's OWN language. A variety of the
            # language being learned says nothing about it.
            variety=None,
        )
        return AudioSegment.from_mp3(audio_path)

    def _synthesize_learned_language_phrase(self, voice_synthesizer, learned_language: str, text: str, *, variety: str) -> AudioSegment:
        """Synthesize a phrase in the learned language (using the woman voice)."""
        audio_path = voice_synthesizer.synthesize_segment(
            text=text,
            voice_type=WOMAN,
            language_code=learned_language,
            speaking_rate=0.9,
            teacher_language=learned_language,
            variety=variety,
        )
        return AudioSegment.from_mp3(audio_path)

    def _get_outro_segments(self, voice_synthesizer, teacher_language: str, learned_language: str = None, is_dialogue=False, *, variety: str) -> list:
        """
        Generate outro. Teacher wraps up, then closing in the learned language.

        That closing line is spoken in the language being learned, so it needs
        the variety like any other line of the lesson: without it the lesson is
        read in the learner's accent right up to the last sentence, which comes
        back in the language's default one.
        """
        segments = []

        if is_dialogue:
            # Dialogue: "That's the end of today's lesson. Come back tomorrow!"
            phrases = DIALOGUE_OUTRO_PHRASES.get(teacher_language, DIALOGUE_OUTRO_PHRASES["en"])
        else:
            # Meaning lessons: word list reminder
            phrases = OUTRO_PHRASES.get(teacher_language, OUTRO_PHRASES["en"])

        segments.append(self._synthesize_teacher_phrase(voice_synthesizer, teacher_language, random.choice(phrases)))
        segments.append(AudioSegment.silent(duration=1500))

        # Positive closing in the LEARNED language
        closing_lang = learned_language or teacher_language
        closings = CLOSING_PHRASES.get(closing_lang, CLOSING_PHRASES["en"])
        segments.append(
            self._synthesize_learned_language_phrase(
                voice_synthesizer, closing_lang, random.choice(closings), variety=variety
            )
        )

        return segments

    def _get_dialogue_intro_audio(self, voice_synthesizer, teacher_language: str) -> AudioSegment:
        """Generate a short teacher intro before a dialogue segment."""
        phrases = DIALOGUE_INTRO_PHRASES.get(teacher_language, DIALOGUE_INTRO_PHRASES["en"])
        return self._synthesize_teacher_phrase(voice_synthesizer, teacher_language, random.choice(phrases))

    def _get_transition_audio(self, voice_synthesizer, teacher_language: str) -> AudioSegment:
        """Generate a short teacher transition phrase between segments."""
        phrases = TRANSITION_PHRASES.get(teacher_language, TRANSITION_PHRASES["en"])
        return self._synthesize_teacher_phrase(voice_synthesizer, teacher_language, random.choice(phrases))

    def _said_at_learners_pace(self, daily_lesson, segments, voice_synthesizer, variety) -> dict:
        """
        The shared parts of a lesson said at its learner's pace and repetition
        (dialogue_tuning): each one's marked script expanded with it and said,
        in memory, by its index in segments. The model is not asked again, and
        the lines are already voiced (the segment cache), so this is mostly
        joining audio. All or nothing, so the lesson is said at one pace: when
        one part cannot be said, none is, the lesson plays the shared audio,
        and its dialogue_tuning is cleared to say so.
        """
        if not daily_lesson.dialogue_tuning:
            return {}
        from zeeguu.core.audio_lessons import lesson_tuning
        from zeeguu.core.audio_lessons.lesson_script.expand import expand

        said = {}
        try:
            values = lesson_tuning.shared_lesson_values(lesson_tuning.LessonTuning(**daily_lesson.dialogue_tuning))
            for idx, segment in enumerate(segments):
                if segment.segment_type == "dialogue_lesson" and segment.audio_lesson_dialogue:
                    part = segment.audio_lesson_dialogue
                    language = part.language
                elif segment.segment_type == "meaning_lesson" and segment.audio_lesson_meaning:
                    part = segment.audio_lesson_meaning
                    language = part.meaning.origin.language
                else:
                    continue
                if not part.marked_script:
                    continue
                said[idx] = voice_synthesizer.say_script(
                    expand(part.marked_script, values),
                    language_code=language.code,
                    # as AudioLessonMeaning says its teacher lines without one
                    teacher_language_code=part.teacher_language.code if part.teacher_language else "en",
                    cefr_level=part.difficulty_level,
                    variety=variety,
                )
        except Exception as e:
            from sentry_sdk import capture_exception

            log(f"[build_daily_lesson] lesson {daily_lesson.id}: shared audio instead: {e}")
            capture_exception(e)
            daily_lesson.dialogue_tuning = None
            return {}
        return said

    def build_daily_lesson(self, daily_lesson: DailyAudioLesson, voice_synthesizer=None, *, variety: str) -> str:
        """
        Build a complete daily lesson by concatenating all segment audio files.

        Args:
            daily_lesson: The DailyAudioLesson instance with segments
            variety: the accent the segments were voiced in, so the lines this
                method adds around them are voiced the same way

        Returns:
            Path to the generated daily lesson MP3 file
        """
        audio_segments = []
        content_segment_count = 0

        # Determine languages for transitions and outro
        teacher_language = None
        learned_language = None
        if daily_lesson.user:
            if daily_lesson.user.native_language:
                teacher_language = daily_lesson.user.native_language.code
            if daily_lesson.user.learned_language:
                learned_language = daily_lesson.user.learned_language.code

        # Process segments in order
        segments_list = list(daily_lesson.segments)
        at_learners_pace = self._said_at_learners_pace(daily_lesson, segments_list, voice_synthesizer, variety)

        for idx, segment in enumerate(segments_list):

            audio_path = None

            if (
                segment.segment_type == "meaning_lesson"
                and segment.audio_lesson_meaning
            ):
                # Add transition before 2nd+ meaning segments
                content_segment_count += 1
                if content_segment_count > 1 and voice_synthesizer and teacher_language:
                    # Add silence then transition phrase
                    audio_segments.append(AudioSegment.silent(duration=2000))
                    transition = self._get_transition_audio(voice_synthesizer, teacher_language)
                    audio_segments.append(transition)
                    audio_segments.append(AudioSegment.silent(duration=1500))

                if idx in at_learners_pace:
                    audio_segments.append(at_learners_pace[idx])
                    continue
                # Use the individual meaning lesson audio
                relative_path = segment.audio_lesson_meaning.audio_file_path
                # Remove leading /audio/ since we're already in /$ZEEGUU_DATA_FOLDER/audio
                if relative_path.startswith("/audio/"):
                    relative_path = relative_path[7:]  # Remove '/audio/'
                audio_path = os.path.join(self.audio_dir, relative_path)

            elif (
                segment.segment_type == "dialogue_lesson"
                and segment.audio_lesson_dialogue
            ):
                content_segment_count += 1
                # Add teacher intro before dialogue
                if voice_synthesizer and teacher_language:
                    intro = self._get_dialogue_intro_audio(voice_synthesizer, teacher_language)
                    audio_segments.append(intro)
                    audio_segments.append(AudioSegment.silent(duration=1500))

                if idx in at_learners_pace:
                    audio_segments.append(at_learners_pace[idx])
                    continue
                relative_path = segment.audio_lesson_dialogue.audio_file_path
                if relative_path.startswith("/audio/"):
                    relative_path = relative_path[7:]
                audio_path = os.path.join(self.audio_dir, relative_path)

            elif (
                segment.segment_type in ["intro", "outro"]
                and segment.daily_audio_lesson_wrapper
            ):
                # Use the wrapper audio
                relative_path = segment.daily_audio_lesson_wrapper.audio_file_path
                audio_path = os.path.join(self.audio_dir, relative_path.lstrip("/"))

            else:
                audio_path = None

            if audio_path and os.path.exists(audio_path):
                log(f"Adding segment audio: {audio_path}")
                audio_segment = AudioSegment.from_mp3(audio_path)
                audio_segments.append(audio_segment)
            else:
                log(
                    f"Warning: Audio file not found for segment {segment.id}: {audio_path}"
                )

        # Add outro after all segments
        if voice_synthesizer and teacher_language and content_segment_count > 0:
            audio_segments.append(AudioSegment.silent(duration=2000))
            has_dialogue = any(s.segment_type == "dialogue_lesson" for s in segments_list)
            audio_segments.extend(
                self._get_outro_segments(
                    voice_synthesizer, teacher_language, learned_language,
                    is_dialogue=has_dialogue, variety=variety,
                )
            )

        # Combine all audio segments
        if audio_segments:
            combined_audio = audio_segments[0]
            for segment in audio_segments[1:]:
                combined_audio += segment
        else:
            # Create a short silence if no audio segments
            log("Warning: No audio segments found, creating empty lesson")
            combined_audio = AudioSegment.silent(duration=1000)  # 1 second silence

        # Save the final daily lesson audio
        output_path = os.path.join(self.daily_lessons_dir, f"{daily_lesson.id}.mp3")
        combined_audio.export(output_path, format="mp3")

        log(f"Generated daily lesson audio: {output_path}")
        return output_path
