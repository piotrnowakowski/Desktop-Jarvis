import esphome.codegen as cg
from esphome.components import audio, microphone
from esphome.components.es8311.audio_dac import ES8311
import esphome.config_validation as cv
from esphome.const import CONF_AUDIO_DAC, CONF_ID, CONF_MICROPHONE

CODEOWNERS = []

EchoCancelMicrophone = cg.esphome_ns.namespace("echo_cancel").class_(
    "EchoCancelMicrophone", cg.Component, microphone.Microphone
)


def _stream_limits(config):
    audio.set_stream_limits(
        min_bits_per_sample=16, max_bits_per_sample=16,
        min_channels=1, max_channels=1,
        min_sample_rate=16000, max_sample_rate=16000,
    )(config)
    return config


CONFIG_SCHEMA = cv.All(
    microphone.MICROPHONE_SCHEMA.extend(
        {
            cv.GenerateID(): cv.declare_id(EchoCancelMicrophone),
            cv.Required(CONF_MICROPHONE): cv.use_id(microphone.Microphone),
            cv.Required(CONF_AUDIO_DAC): cv.use_id(ES8311),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _stream_limits,
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await microphone.register_microphone(var, config)
    cg.add(var.set_source(await cg.get_variable(config[CONF_MICROPHONE])))
    cg.add(var.set_dac(await cg.get_variable(config[CONF_AUDIO_DAC])))
