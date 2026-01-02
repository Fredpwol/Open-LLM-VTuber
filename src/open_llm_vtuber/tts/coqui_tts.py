import os
from typing import Optional
from loguru import logger
import torch
from .tts_interface import TTSInterface

# Fix for PyTorch 2.6 weights_only issue with CoquiTTS
def _patch_torch_load():
    """Patch torch.load to handle CoquiTTS model loading with weights_only=False."""
    original_load = torch.load
    
    def patched_load(f, map_location=None, pickle_module=None, weights_only=None, **kwargs):
        # If weights_only is not explicitly set, use False for TTS models
        if weights_only is None:
            weights_only = False
        return original_load(f, map_location=map_location, pickle_module=pickle_module, weights_only=weights_only, **kwargs)
    
    torch.load = patched_load

# Apply the patch before importing TTS
_patch_torch_load()

try:
    from TTS.api import TTS
except ImportError:
    TTS = None


class TTSEngine(TTSInterface):
    """
    CoquiTTS engine implementation supporting both single-speaker and multi-speaker modes.
    """

    def __init__(
        self,
        model_name: Optional[str] = None,
        speaker_wav: Optional[str] = None,
        language: Optional[str] = "en",
        device: Optional[str] = None,
    ):
        """
        Initialize CoquiTTS engine.

        Args:
            model_name: Name of the TTS model to use. If None, will use default model.
            speaker_wav: Path to speaker wav file for voice cloning. Only used in multi-speaker mode.
            language: Language code for multi-lingual models. Default is "en".
            device: Device to run model on ("cuda", "cpu", etc). If None, will auto-detect.
        """
        if TTS is None:
            raise RuntimeError("CoquiTTS is not installed. Please install it with: uv add TTS")
        
        # Auto-detect device if not specified
        if device:
            self.device = device
        else:
            logger.info("coqui_tts: Using default device")
            self.device = "cuda" if torch.cuda.is_available() else "cpu"

        logger.info(f"coqui_tts: Using device: {self.device}")

        try:
            # Initialize TTS model
            if model_name:
                self.tts = TTS(model_name=model_name).to(self.device)
            else:
                # Use default model if none specified
                self.tts = TTS().to(self.device)

            self.speaker_wav = speaker_wav
            self.language = language

            # Check if model is multi-speaker
            self.is_multi_speaker = (
                hasattr(self.tts, "speakers") and self.tts.speakers is not None
            )

        except Exception as e:
            raise RuntimeError(f"Failed to initialize CoquiTTS model: {str(e)}")

    def generate_audio(self, text: str, file_name_no_ext: Optional[str] = None) -> str:
        """
        Generate speech audio file using CoquiTTS.

        Args:
            text: Text to synthesize
            file_name_no_ext: Output filename without extension (optional)

        Returns:
            Path to generated audio file
        """
        try:
            # Generate output path
            output_path = self.generate_cache_file_name(file_name_no_ext, "wav")

            # Generate speech based on speaker mode
            if self.speaker_wav:
                # Multi-speaker mode with voice cloning
                self.tts.tts_to_file(
                    text=text,
                    speaker_wav=self.speaker_wav,
                    language=self.language,
                    file_path=output_path,
                )
            else:
                # Single speaker mode
                self.tts.tts_to_file(text=text, file_path=output_path)

            if not os.path.exists(output_path):
                raise FileNotFoundError(
                    f"Failed to generate audio file at {output_path}"
                )

            return output_path

        except Exception as e:
            raise RuntimeError(f"Failed to generate audio: {str(e)}")

    @staticmethod
    def list_available_models() -> list:
        """
        List all available CoquiTTS models.

        Returns:
            List of available model names
        """
        if TTS is None:
            raise RuntimeError("CoquiTTS is not installed. Please install it with: uv add TTS")
        
        try:
            return TTS().list_models()
        except Exception as e:
            raise RuntimeError(f"Failed to list available models: {str(e)}")

    def get_speaker_info(self) -> dict:
        """
        Get information about available speakers for multi-speaker models.

        Returns:
            Dictionary containing speaker information
        """
        if not self.is_multi_speaker:
            return {"multi_speaker": False}

        try:
            return {
                "multi_speaker": True,
                "speakers": self.tts.speakers,
                "languages": self.tts.languages
                if hasattr(self.tts, "languages")
                else None,
            }
        except Exception as e:
            raise RuntimeError(f"Failed to get speaker information: {str(e)}")
