import esphome.codegen as cg
from esphome.components import audio, speaker
import esphome.config_validation as cv
from esphome.const import (
    CONF_BITS_PER_SAMPLE,
    CONF_ID,
    CONF_NUM_CHANNELS,
    CONF_OUTPUT_SPEAKER,
    CONF_SAMPLE_RATE,
)
from esphome.core.entity_helpers import inherit_property_from

VoiceLevelSpeaker = cg.esphome_ns.namespace("voice_level").class_(
    "VoiceLevelSpeaker", cg.Component, speaker.Speaker
)


def _stream_limits(config):
    audio.set_stream_limits(min_bits_per_sample=16, max_bits_per_sample=16)(config)
    return config


CONFIG_SCHEMA = cv.All(
    speaker.SPEAKER_SCHEMA.extend(
        {
            cv.GenerateID(): cv.declare_id(VoiceLevelSpeaker),
            cv.Required(CONF_OUTPUT_SPEAKER): cv.use_id(speaker.Speaker),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _stream_limits,
)


def FINAL_VALIDATE_SCHEMA(config):
    for prop in (CONF_BITS_PER_SAMPLE, CONF_NUM_CHANNELS, CONF_SAMPLE_RATE):
        inherit_property_from(prop, CONF_OUTPUT_SPEAKER)(config)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await speaker.register_speaker(var, config)
    await cg.add_variable(var.set_output_speaker, config[CONF_OUTPUT_SPEAKER])
